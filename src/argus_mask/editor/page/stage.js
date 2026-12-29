// A face on a three.js stage: load a model, pose it, show it in any box, or take a still of it.
// Shared by the editor (index.html) and the saved-faces page (faces.html). A LAM Gaussian-splat head
// (format "lam-splat") is drawn by the viewer's splat.js instead, live, through the same poses and motion.

import * as THREE from 'three';
import { GLTFLoader } from './viewer/vendor/loaders/GLTFLoader.js';
import { Look, lookOptions } from './viewer/look.js';
import { Backdrop } from './viewer/backdrop.js';
import { ARMS_DOWN, BodyLife, HeadTurn, STANDING, contactShadow, setPose } from './viewer/rig.js';
import { ARKIT, AXES, Motion, blend, lipBudget } from './viewer/motion.js';
import { api, reach } from './reach.js';

// Real speech for the preview: 12 s of Audio2Face weights (talk.json, no audio), looped with a pause, so a
// face is judged speaking as it will on a screen: the same lip budget, rest set and idle life (motion.js).
const TALK_GAP_S = 1.5;
let talk = null;
const talkReady = fetch('talk.json').then((r) => (r.ok ? r.json() : null)).then((data) => {
  if (!data) return;
  const at = data.names.map((n) => ARKIT.indexOf(n));
  talk = { fps: data.fps, frames: data.frames.map((f) => { const w = new Float32Array(ARKIT.length); f.forEach((v, i) => { if (at[i] >= 0) w[at[i]] = v; }); return w; }) };
}).catch(() => {});

const NONE = new Float32Array(ARKIT.length);
const talkOut = new Float32Array(ARKIT.length);
const fixed = (weights) => { const w = new Float32Array(ARKIT.length); for (const [n, v] of Object.entries(weights)) w[ARKIT.indexOf(n)] = v; return () => ({ weights: w, live: true }); };

// Each pose gives the frame weights (ARKit order) at t seconds, and whether it is speech (no idle life).
export const POSES = {
  rest: () => ({ weights: NONE, live: false }),
  speak: (t) => {
    if (!talk) return { weights: NONE, live: false };
    const loop = talk.frames.length / talk.fps + TALK_GAP_S;
    const at = (t % loop) * talk.fps;
    const i = Math.floor(at);
    const f = talk.frames;
    if (i >= f.length) return { weights: NONE, live: false };
    if (i + 1 >= f.length) return { weights: f[i], live: true };
    // Between frames as a screen plays them (motion.js `blend`): smooth, through every frame.
    blend(f[Math.max(0, i - 1)], f[i], f[i + 1], f[Math.min(f.length - 1, i + 2)], at - i, talkOut);
    return { weights: talkOut, live: true };
  },
  open: fixed({ jawOpen: 0.6, mouthFunnel: 0.1 }),
  smile: fixed({ mouthSmileLeft: 0.7, mouthSmileRight: 0.7, jawOpen: 0.12 }),
};
export { talkReady };

// Where a face's model is fetched from: a splat head by its own file name (the splat renderer wants a URL
// ending .zip). *query*: the page's own (from=, v=).
// *framing*: another framing the face has (waist), else its head.
export function modelUrl(faceId, manifest, query = '', framing = 'head') {
  const splat = manifest.model && manifest.model.format === 'lam-splat';
  const path = `/face/${encodeURIComponent(faceId)}/model${splat ? `/${encodeURIComponent(manifest.model.file)}` : ''}`;
  const all = [query, framing !== 'head' ? `framing=${encodeURIComponent(framing)}` : ''].filter(Boolean).join('&');
  return api(all ? `${path}?${all}` : path);
}

// The rest sets and each face's choice (GET /expressions), fetched once per page; fresh() after a change.
// A fetch that failed is not kept: the next call asks again, or one error hid the picker until a reload.
let setsCache = null;
export function restSets(fresh = false) {
  if (!setsCache || fresh) {
    const asked = reach('/expressions').then((r) => (r.ok ? r.json() : null)).catch(() => null)
      .then((sets) => { if (!sets && setsCache === asked) setsCache = null; return sets; });
    setsCache = asked;
  }
  return setsCache;
}

function dispose(root) {
  root.traverse((node) => {
    if (!node.isMesh) return;
    node.geometry?.dispose();
    for (const m of [].concat(node.material || [])) {
      for (const v of Object.values(m)) if (v && v.isTexture && !v.userData.shared) v.dispose();  // look.js's skin detail is shared
      m.dispose();
    }
  });
}

// Two splat renderers building at once stall each other (the page's thumbnails and a review opened meanwhile:
// "did not load in 20 s"), so every stage on the page builds its splat head in turn.
let splatQueue = Promise.resolve();
function oneSplatAtATime(build) {
  const turn = splatQueue.then(build);
  splatQueue = turn.catch(() => {});
  return turn;
}

export class Stage {
  constructor({ animate = true } = {}) {
    this.renderer = new THREE.WebGLRenderer({ antialias: true });
    this.renderer.outputColorSpace = THREE.SRGBColorSpace;
    this.scene = new THREE.Scene();
    this.scene.background = new THREE.Color('#101216');
    this.camera = new THREE.PerspectiveCamera(30, 1, 0.01, 100);
    // The viewer's own look (look.js), so a face looks here as it will on a screen. Medium by default;
    // the page's ?quality= and single switches apply as in the viewer.
    this.look = new Look(this.renderer, this.scene, this.camera, lookOptions(new URLSearchParams(location.search), 'medium'));
    this.pivot = new THREE.Group();
    this.scene.add(this.pivot);
    this.targets = new Map();
    this.pose = 'speak';
    this.turn = false;
    this.motion = new Motion();
    this.restWeights = {};
    this.restLife = 1;
    this.restName = null;
    this.headTurn = { yaw: 0, pitch: 0, roll: 0 };
    this.spin = 0;
    this.shown = new Float32Array(ARKIT.length);
    this.lastT = null;
    this.loaded = false;
    this.host = null;
    this.splat = null;       // a SplatHead (splat.js) while a splat face is loaded
    this.splatBox = null;    // the element it draws in
    this.onResize = () => this.resize();
    window.addEventListener('resize', this.onResize);
    if (animate) {
      const tick = (now) => {
        if (this.disposed) return;
        requestAnimationFrame(tick);
        if (this.loaded && this.host) this.frame(now / 1000);
      };
      requestAnimationFrame(tick);
    }
  }

  // A face's model: a .glb (format "gltf", the default) or a LAM splat head's .zip ("lam-splat").
  // Loads may overlap (a quick second click): only the latest one shows; an earlier one that finishes later is
  // thrown away, or a splat renderer it made would be left running, unseen, over the face asked for.
  // Resolves true once this face is shown, false if a later load superseded it (the caller should stop there).
  // *body*: the model shows the body ('waist' or 'full'): its arms stand down from the A-pose they are built in,
  // and a full body stands on the floor.
  async load(modelUrl, framing = {}, format = 'gltf', { body = null, limits = null } = {}) {
    if (this.disposed) return false;
    const gen = (this.loads = (this.loads || 0) + 1);
    if (format === 'lam-splat') return this.loadSplat(modelUrl, framing, gen, limits);
    const gltf = await new GLTFLoader().loadAsync(modelUrl);
    if (gen !== this.loads) { dispose(gltf.scene); return false; }
    this.dropSplat();
    for (const child of [...this.pivot.children]) dispose(child);
    this.pivot.clear();
    this.targets = new Map();
    this.pivot.add(gltf.scene);
    this.look.apply(gltf.scene);
    this.body = null;
    if (body) {
      setPose(THREE, gltf.scene, body === 'full' ? STANDING : ARMS_DOWN);
      this.body = new BodyLife(THREE, gltf.scene);   // breathing and weight shifts, as on a screen
      if (body === 'full') contactShadow(THREE, gltf.scene, this.pivot);   // turns with the turntable
    }
    this.neck = new HeadTurn(THREE, gltf.scene);   // a rigged head turns at the neck; the pivot is the turntable
    gltf.scene.traverse((node) => {
      if (node.isMesh && node.morphTargetDictionary) {
        for (const [name, index] of Object.entries(node.morphTargetDictionary)) {
          if (!this.targets.has(name)) this.targets.set(name, []);
          this.targets.get(name).push({ influences: node.morphTargetInfluences, index });
        }
      }
    });
    this.motion = new Motion({ budget: lipBudget(gltf.scene), rest: this.restWeights, life: this.restLife });
    this.camera.fov = framing.fov || 30;
    this.camera.position.set(0, framing.height || 0, framing.distance || 0.6);
    this.camera.lookAt(0, framing.height || 0, 0);
    this.loaded = true;
    this.resize();
    this.look.focus(gltf.scene);
    return true;
  }

  async loadSplat(modelUrl, framing, gen, limits) {
    const { SplatHead, readSkin, jawCap, jawKnee } = await import('./viewer/splat.js');
    const skin = await readSkin(modelUrl);
    if (gen !== this.loads) return false;
    this.dropSplat();
    this.dropBackdrop();   // a splat head draws its own backdrop: a mesh one would stay allocated, unseen
    // A mesh backdrop still loading is no longer the latest scene: it must not install under this head.
    this.sceneLoads = (this.sceneLoads || 0) + 1;
    for (const child of [...this.pivot.children]) dispose(child);
    this.pivot.clear();
    this.targets = new Map();
    // In its host, in the flow like the canvas it replaces; a stage with no host (stills) draws off screen.
    const box = document.createElement('div');
    box.style.cssText = this.host ? 'width: 100%; height: 100%;' : 'position: fixed; left: -10000px; top: 0; width: 240px; height: 288px;';
    (this.host || document.body).prepend(box);
    this.renderer.domElement.style.display = 'none';
    this.splatBox = box;
    let head;
    try {
      head = await oneSplatAtATime(() => SplatHead.create(box, { url: modelUrl, framing, skin, instant: true, limits }));
    } catch (err) {
      this.dropBox(box);
      throw err;
    }
    if (gen !== this.loads) { head.dispose(); this.dropBox(box); return false; }
    this.splat = head;
    this.motion = new Motion({ budget: skin.budget, rest: this.restWeights, life: this.restLife, cap: jawCap(jawKnee(limits)) });
    this.loaded = true;
    return true;
  }

  // Done with for good: the loop and the resize listener stop, a load in flight is superseded (it throws away what
  // it made), and the head, the backdrop and the WebGL context are let go. A page has only so many live contexts
  // (about 16): past that the browser drops the oldest, and its preview goes blank.
  dispose() {
    this.disposed = true;
    this.loads = (this.loads || 0) + 1;
    this.sceneLoads = (this.sceneLoads || 0) + 1;
    this.loaded = false;
    this.host = null;
    window.removeEventListener('resize', this.onResize);
    this.dropSplat();
    this.dropBackdrop();
    for (const child of [...this.pivot.children]) dispose(child);
    this.pivot.clear();
    this.renderer.domElement.remove();
    this.renderer.dispose();
    this.renderer.forceContextLoss();
  }

  dropSplat() {
    if (this.splat) this.splat.dispose();
    if (this.splatBox) this.splatBox.remove();
    this.splat = null;
    this.splatBox = null;
    this.renderer.domElement.style.display = '';
  }

  // A splat load that failed or was superseded takes its box away. Unless a later load has taken the stage since
  // (it dropped this box and hid the canvas for its own), the stage is still this load's: show the canvas again,
  // or a later load that failed before it took the stage would leave it blank.
  dropBox(box) {
    if (this.splatBox === box) this.dropSplat(); else box.remove();
  }

  dropBackdrop() {
    this.backdrop?.dispose();
    this.backdrop = null;
    this.scene.background = new THREE.Color('#101216');
    this.look.tintRims(null);
  }

  attach(host) {
    this.host = host;
    host.prepend(this.renderer.domElement);
    if (this.splatBox) {
      this.splatBox.style.cssText = 'width: 100%; height: 100%;';
      host.prepend(this.splatBox);
    }
    this.resize();
  }

  resize() {
    if (!this.host) return;
    const box = this.host.getBoundingClientRect();
    if (!box.width || !box.height) return;
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    this.renderer.setSize(box.width, box.height, false);
    this.camera.aspect = box.width / box.height;
    this.camera.updateProjectionMatrix();
    this.look.setSize(box.width, box.height);
    this.backdrop?.setSize(this.renderer.domElement.width, this.renderer.domElement.height);
  }

  // A backdrop behind the face (backdrop.js), as a screen shows it; '' or null for the plain background.
  // A splat head draws it itself (splat.js setScene). Changes may overlap: only the latest one stays.
  async setScene(name) {
    const gen = (this.sceneLoads = (this.sceneLoads || 0) + 1);
    if (this.splat) {
      this.dropBackdrop();   // the mesh one is not drawn under a splat head, and would come back stale after it
      await this.splat.setScene(name, { quality: this.look.summary.quality });   // keeps only its latest itself
      return;
    }
    const made = name ? await Backdrop.create(THREE, this.renderer, name, { quality: this.look.summary.quality }) : null;
    if (this.splat) {
      made?.dispose();
      // loadSplat drops the mesh backdrop and bumps sceneLoads once, so this request is still the latest
      // scene when the count moved by that one. A newer setScene has moved it further, and wins.
      if (this.sceneLoads === gen || this.sceneLoads === gen + 1) {
        await this.splat.setScene(name, { quality: this.look.summary.quality });
      }
      return;
    }
    if (gen !== this.sceneLoads) { made?.dispose(); return; }
    this.backdrop?.dispose();
    this.backdrop = made;
    this.scene.background = made ? made.texture : new THREE.Color('#101216');
    this.look.tintRims(made ? made.meta.tint : null);
    if (made) made.setSize(this.renderer.domElement.width, this.renderer.domElement.height);
  }

  // A splat head's shot (splat.js setShot): close, wide, or '' for the one its background suits. A mesh head has none.
  setShot(shot) { this.splat?.setShot(shot); }

  weigh(name, value) {
    for (const { influences, index } of this.targets.get(name) || []) influences[index] = value;
  }

  // The rest set this stage shows (a set's weights and life, from GET /expressions).
  setRest(set) {
    this.restWeights = (set && set.weights) || {};
    this.restLife = set && Number.isFinite(set.life) ? set.life : 1;
    this.motion.setRest(this.restWeights);
    this.motion.idle.life = this.restLife;
  }

  frame(t) {
    const dt = this.lastT === null ? 0 : Math.min(0.1, t - this.lastT);
    this.lastT = t;
    const pose = POSES[this.pose](t);
    // Relax towards the frame's weights (a cut between speech and rest would snap the mouth).
    const k = 1 - Math.exp(-14 * dt);
    for (let i = 0; i < this.shown.length; i += 1) this.shown[i] += (pose.weights[i] - this.shown[i]) * (pose.live ? 1 : k);
    const { weights, head } = this.motion.present(this.shown, ARKIT, { live: pose.live, t, dt });
    const rad = Math.PI / 180;
    const idle = head || { yaw: 0, pitch: 0, roll: 0 };
    for (const axis of AXES) this.headTurn[axis] += (idle[axis] - this.headTurn[axis]) * (1 - Math.exp(-6 * dt));
    this.spin += ((this.turn ? 0.6 : 0) - this.spin) * 0.08;
    if (this.splat) {   // the turn button turns the head itself: a splat head has nothing to stand on
      this.splat.set(weights, ARKIT, { ...this.headTurn, yaw: this.headTurn.yaw + this.spin / rad });
      this.splat.step(t);
      return;
    }
    for (let i = 0; i < ARKIT.length; i += 1) this.weigh(ARKIT[i], weights[i]);
    this.body?.apply(t, this.headTurn.pitch);
    if (this.neck?.rigged) {
      this.neck.apply(this.headTurn.pitch, this.headTurn.yaw, this.headTurn.roll);
      this.pivot.rotation.set(0, this.spin, 0);
    } else {
      this.pivot.rotation.set(this.headTurn.pitch * rad, this.spin + this.headTurn.yaw * rad, this.headTurn.roll * rad);
    }
    this.backdrop?.update(t);
    this.look.render();
  }

  // A still of the loaded face at rest, as a data URL: for a card, without a live canvas per card.
  // A promise of one for a splat head (its drawing waits on a depth sort); await either.
  snapshot(width = 240, height = 288) {
    if (this.splat) return this.splatSnapshot(width, height);
    this.renderer.setPixelRatio(1);
    this.renderer.setSize(width, height, false);
    this.camera.aspect = width / height;
    this.camera.updateProjectionMatrix();
    for (const name of this.targets.keys()) this.weigh(name, this.restWeights[name] ?? 0);   // at rest, in its rest set
    this.pivot.rotation.set(0, 0, 0);
    this.neck?.apply(0, 0, 0);
    this.look.setSize(width, height);
    this.look.render();
    const still = this.renderer.domElement.toDataURL('image/jpeg', 0.85);
    this.resize();   // a live stage goes back to its host's size and aspect (one with no host has none to keep)
    return still;
  }

  async splatSnapshot(width, height) {
    if (!this.host) Object.assign(this.splatBox.style, { width: `${width}px`, height: `${height}px` });
    this.splat.set(ARKIT.map((n) => this.restWeights[n] ?? 0), ARKIT, null);   // at rest, in its rest set
    await this.splat.exact();
    return this.splat.canvas.toDataURL('image/jpeg', 0.85);   // in the same frame as the draw, before it is presented
  }

  // Pose buttons for this stage, and for any linked ones: a comparison moves both faces together. With
  // *faceId*, a rest-set picker too, starting at that face's own set; *onRest(name)* is told of a change
  // (the saved-faces page keeps it; elsewhere the choice only previews).
  poseButtons(bar, linked = [], { faceId = null, onRest = null } = {}) {
    const all = [this, ...linked];
    const call = Symbol('poseButtons');
    bar.poseCall = call;   // a later call on this bar supersedes this one's picker
    restSets().then((sets) => {
      if (!sets || !bar.isConnected || bar.poseCall !== call) return;
      const pick = Object.assign(document.createElement('select'), { title: 'Rest set: the expression the face holds at rest and speaks from' });
      for (const name of Object.keys(sets.sets)) pick.append(new Option(`rest: ${name}`, name));
      // A face's own set; with no face, the one this stage was last shown (a modal opened and closed keeps it).
      const start = faceId ? sets.faces[faceId] : this.restName;
      pick.value = start && start in sets.sets ? start : sets.default;
      const show = () => { for (const st of all) { st.setRest(sets.sets[pick.value]); st.restName = pick.value; } };
      pick.onchange = () => { show(); if (onRest) onRest(pick.value); };
      show();
      bar.append(pick);
    });
    bar.replaceChildren();
    for (const name of Object.keys(POSES)) {
      const b = Object.assign(document.createElement('button'), { type: 'button', textContent: name });
      b.dataset.pose = name;
      b.classList.toggle('on', name === this.pose);
      b.onclick = () => {
        for (const st of all) st.pose = name;
        for (const x of bar.children) if (x.dataset.pose) x.classList.toggle('on', x === b);
      };
      bar.append(b);
    }
    const spin = Object.assign(document.createElement('button'), { type: 'button', textContent: 'turn' });
    spin.classList.toggle('on', this.turn);
    spin.onclick = () => {
      const turn = !this.turn;
      for (const st of all) st.turn = turn;
      spin.classList.toggle('on', turn);
    };
    bar.append(spin);
  }
}
