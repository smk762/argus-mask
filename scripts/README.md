# Building a stock head

`src/argus_mask/editor/build_head.py` builds a head for argus-mask with [MPFB](https://static.makehumancommunity.org/mpfb.html), the MakeHuman plugin for Blender, and exports it as a `.glb` with the 52 ARKit face shapes. It runs headless. A preset under `stock_heads/` is the whole recipe, so another synthetic head is another preset.

Blender and MPFB are authoring tools. Nothing in the package imports them, and neither is needed to run argus-mask.

**To get the head without building it**, run `python scripts/fetch_stock_head.py` (or `make head`) from the repo root. It downloads the built model named in `stock_heads/<id>.lock.json`, checks its size and sha256, and writes it with its manifest under `assets/`. The rest of this page is for building a head yourself.

## What you need

| What | Version used | Where from | sha256 |
|---|---|---|---|
| Blender | 4.5.15 LTS, Linux x64 | <https://download.blender.org/release/Blender4.5/> | `0d2b8bb2efe97e6c8eb57de6b7322f8800e1984e3125b60decca5f6771e4773e` |
| MPFB extension | 2.0.18 | <https://extensions.blender.org/add-ons/mpfb/> | `c075b3e9b94b8e5556a5f03f4653602d02ea306de08126e8f55ed6dee28a2dad` |
| MakeHuman system assets pack | `makehuman_system_assets_cc0.zip` | <https://static.makehumancommunity.org/assets/assetpacks/makehuman_system_assets.html> | `b542127a8e25547c7c29c19f2d1d2adb9a664c80396ecd694095dbc8028a0107` |
| Faceunits 01 pack | `faceunits01.zip` | <https://static.makehumancommunity.org/assets/assetpacks/faceunits01.html> | `d113107bd7eb59f3af4df6fc0ec29bfcc593f496d0b336aec14f086a80ce7146` |

MPFB needs Blender 4.2 or later. Other versions may work; these are the ones the first head was built with.

## Set up, once

Keep Blender's user files out of your home directory by pointing `BLENDER_USER_RESOURCES` at a directory of your choice. `$WORK` below is any scratch directory.

```bash
export BLENDER_USER_RESOURCES=$WORK/user

# Blender: unpack the tarball; no install step.
mkdir -p $WORK/blender && tar -xJf blender-4.5.15-linux-x64.tar.xz -C $WORK/blender --strip-components=1

# MPFB: install the extension zip and enable it.
$WORK/blender/blender -b --command extension install-file -r user_default --enable add-on-mpfb-v2.0.18.zip

# Asset packs: unzip both into MPFB's user data directory. Each zip holds top-level
# directories (skins/, hair/, eyes/, targets/, packs/ ...) that merge into it.
DATA=$BLENDER_USER_RESOURCES/extensions/.user/user_default/mpfb/data
mkdir -p $DATA
python3 -m zipfile -e makehuman_system_assets_cc0.zip $DATA
python3 -m zipfile -e faceunits01.zip $DATA

# Clothes: the stock heads wear a garment from the community's suits02 pack (CC0, 183 MB).
# Only its clothes/<garment>/ directory and packs/suits02.json (the index MPFB reads the
# licence and author from) are needed; the whole pack merges in the same way.
python3 -m zipfile -e suits02_cc0.zip $DATA
```

| Pack | Licence | Download | sha256 |
|---|---|---|---|
| suits02 | CC0 | <https://files.makehumancommunity.org/asset_packs/suits02/suits02_cc0.zip> | `437f4d7ab92b698c1fb1047e7d62b22c11f195b2473e936118661dc8e6b7eb7a` |

More packs install from the editor's **Asset packs** page (`/packs.html`): it browses the MakeHuman community's packs by asset type and licence, and installs one by id into the same data directory, from the URL and sha256 in `src/argus_mask/editor/asset_catalogue.json`. Refresh that catalogue with `python scripts/make_asset_catalogue.py` (it reads the community's pack pages, and downloads only zips that are new or changed, to hash them) and review the diff before committing it.

A preset's `assets.hair` names a hairstyle. The Asset packs page installs MakeHuman's community packs: `hair01` is CC0, `hair02` and `hair03` are CC-BY, so a face that wears one carries a credit. Checked on both stock heads (nods, turns, glances and speech) and clear of the eyes and the collar: `rehmanpolanski_hair_bun_brown` (a tight bun) and `elvs_double_mh_braid` from `hair01`, and `elvs_50s_updo` from `hair02`. `bob01` and `bob02` cover an eye, and the editor says so. Dense styles go over a preset's 30,000 triangles and are refused: `elvs_grump_hair`, `culturalibre_hair_14` and `elvs_short_side_do` do.

A preset's `assets.clothes` lists garments as `clothes/<dir>/<file>.mhclo`. The body under a garment is removed, as MakeHuman does, and the garment is cut with the bust. A garment carries no face shapes. `thegreatengineer_galactic_warrior_uniform` (by TheGreatEngineer, CC0) is a high-collared tunic that reads as a ship's crew uniform; from a bust only its collar and shoulders show.

## Build a head

From the repo root:

```bash
export BLENDER_USER_RESOURCES=$WORK/user
$WORK/blender/blender -b -P src/argus_mask/editor/build_head.py -- \
    --preset scripts/stock_heads/stock-01.json --out assets/stock-01/head.glb
```

It writes the model and, beside it, `head.recipe.json`: the versions, assets, triangle counts and textures actually used. The script exits with status 2 and writes nothing if the preset cannot be built or the result is over budget.

Then write the manifest. The provenance must say enough to rebuild the head:

```bash
argus-mask inspect assets/stock-01/head.glb --write-manifest \
    --id stock-01 --name "Stock head 01" --kind stock \
    --source "Built with src/argus_mask/editor/build_head.py from scripts/stock_heads/stock-01.json: Blender 4.5.15 LTS, MPFB 2.0.18, asset packs makehuman_system_assets and faceunits01" \
    --license "CC0-1.0" \
    --distance 0.9 --height -0.08 \
    --notes "MakeHuman base mesh and targets (bundled with MPFB 2.0.18); skin young_caucasian_male, hair short02, eyes high-poly (brown), eyebrow001, eyelashes01, teeth_base, tongue01 (makehuman_system_assets pack, CC0); ARKit face units by Mika Suominen (faceunits01 pack, CC0). Phenotype: adult, age macro 0.6. A generated character, not a real person. Revision 2: tongue flattened to lie on the floor of the mouth, and it drops with the chin under jawOpen; upper teeth lowered 2.5 mm; inside of the mouth darkened with vertex colours; mouthPucker scaled 1.5x; teeth texture brightened; brows and lashes blended instead of cut out."
```

`--distance` and `--height` set the camera framing; the default (0.6 m) is too close for a bust. The model's origin is on the centre line at eye height, halfway through the skull, and the face looks down +Z. Every head is skinned to MPFB's `game_engine` rig (53 bones, Unreal-style names: `pelvis`, `spine_01`…`03`, `neck_01`, `head`, …), so screens turn the head at the neck while the shoulders stay still. A rebuild changes the model's sha256, so write the manifest again after each one.

`assets/` is gitignored: model files are never committed.

## Publishing a head

To let clones download a head you built, upload the `.glb` to the repo's `stock-heads` GitHub release under a new file name (never replace a published file: lock files pin its sha256), then write `stock_heads/<id>.lock.json` with the download `url`, the file's `size` in bytes, and the `manifest` you just wrote. `tests/test_fetch_stock_head.py` checks every committed lock. The release's tag has no digits in it on purpose: `hatch-vcs` reads any tag with a number as a version.

## The preset

| Field | Meaning |
|---|---|
| `phenotype` | MakeHuman's macro settings, each 0 to 1: `gender`, `age`, `muscle`, `weight`, `proportions`, `height`, `cupsize`, `firmness`, and `race` (`asian`, `caucasian`, `african`). |
| `assets` | Paths under MPFB's data directory: `skin` (`.mhmat`), and `eyes`, `eyebrows`, `eyelashes`, `teeth`, `tongue`, `hair` (`.mhclo`). Hair is optional. `clothes` is a list of one to three `.mhclo` paths under `clothes/` (an outfit, and optionally a hat); it is required; MPFB hides the skin under them, so they add few triangles. The system pack's clothes are CC0. |
| `targets` | MakeHuman modelling targets beyond the phenotype, by name from `src/argus_mask/editor/modifiers.json`: 117 sliders over the head, forehead, brow ridge, eyes, ears, cheeks, nose, mouth, chin and neck, -1 to 1 (0 to 1 for the one-way face shapes such as `head-square`). Left and right are one slider. They are baked with the phenotype, so the face shapes, teeth and clothes fit the result. CC0, bundled with MPFB. `modifiers.json` is generated from MPFB's own catalogue by `scripts/make_modifiers.py --mpfb <MPFB's extension directory>`; run it again after an MPFB upgrade. |
| `bust` | Where the body is cut: `height_m` below the top of the head, `half_width_m` either side of the centre line. |
| `max_texture_px` | Cap for opaque textures, stored as JPEG. |
| `max_alpha_texture_px` | Cap for textures with real transparency (hair, lashes, brows), stored as PNG. |
| `max_triangles` | Default 45,000 (the budget for weak screens, which `inspect` warns about), up to 120,000. The build fails above it, after the garments have been thinned: when a build is over budget, the recipe decimates the clothes alone, all by one ratio, never below 40% of their triangles (the face, hands and hair keep every one; a garment's own shapes, such as a collar's `jawOpen`, are carried over). The recipe report says what was thinned (`decimated`). |
| `mouth.tongue_flatten` | Squashes the tongue's rest shape toward its underside: 1 leaves it, 0.6 makes it 60% as tall. Setting this (or `tongue_drop_mm`) also makes the whole tongue drop with its tip under `jawOpen`. |
| `mouth.tongue_drop_mm` | Lowers the tongue's rest shape by this much more. |
| `mouth.upper_teeth_drop_mm` | Lowers the upper teeth, so their edge shows below the upper lip in an open mouth. |
| `mouth.cavity_shade` | How dark the back of the mouth gets, as a multiplier on its texture (0.02 is nearly black). Leave it out for no shading. |
| `shape_scale` | Face shapes to exaggerate or soften, by name: `{"mouthPucker": 1.5}` moves every vertex 1.5 times as far. |
| `texture_gain` | Brightness multiplier for a part's texture, by part: `{"teeth": 1.3}`. |
| `accessories` | Optional, up to four. Small rigid pieces the recipe makes from primitives (our own, CC0) and places on the dressed body by casting rays at it, each skinned to one bone so it follows: `{"kind": "badge", "side": "left", "colour": "#c9a227"}`. Kinds: `badge` (a round badge on the chest, on `spine_03`), `pins` (two studs on the collar's outer face beside the throat, on `spine_03`), `earpiece` (a bud at the ear, on `head`). `side` is the wearer's. Each kind once per side. The recipe report says where each was placed, or that it could not be. |
| `garment_colours` | Optional. A colourway per garment worn, by its reference in `assets.clothes`: `{"clothes/x/x.mhclo": {"colour": "#1d2b4f", "mode": "solid"}}`. `tint` (the default) keeps the fabric's shading and detail; `solid` paints the garment's colour texture one colour, which also removes print it carries (a logo, an emblem: some community garments have them, and the Red Cross emblem may not be shown). Baked into the colour texture only, never a normal or roughness map. |
| `hair_colour` | Optional. Bakes a hair colour into the hair's texture, keeping its strand variation: `{"eumelanin": 0.35, "pheomelanin": 0.85, "parts": ["hair", "eyebrows"]}`. `eumelanin` (brown to black) and `pheomelanin` (red to ginger) are 0 to 1; neither gives near-white. `dye` (`#rrggbb`) is mixed over that by `dye_strength` (0 to 1). `parts` is what takes the colour: `hair` (the default), `eyebrows`, `eyelashes`. Leave it out and the hair keeps its own colour. The colour model is `src/argus_mask/editor/hair_colour.py`. |
| `blend_parts` | Parts whose transparency stays blended (soft edges) instead of becoming a cut-out. Only for parts that lie flat on the skin: `["eyebrows", "eyelashes"]`. |

**18 and over, and dressed.** `phenotype.age` below 0.3542 is refused: on MakeHuman's scale that is 18 years (below 0.5 the macro maps to years as 1 + 48 × age; 0.5 is about 25). Every head wears clothes: `assets.clothes` must name at least one garment, and the editor also requires one of them to be an outfit, not only a hat.

## What the script does to the model

- Bakes the phenotype into the mesh, then loads the 52 face units and has MPFB interpolate them onto the eyes, lashes, brows, teeth, tongue and hair. glTF cannot drive one mesh's morph targets from another, so each part carries its own copies of the shapes that move it.
- Removes MakeHuman's helper geometry, cuts the bust with three planes, and centres the head.
- Recolours the parts `hair_colour` names, then applies `texture_gain`.
- Converts opaque textures to JPEG and drops normal maps.
- Exports without Draco, meshopt or KTX2, with sparse morph targets and no morph normals.
- Rewrites blended materials as alpha cut-outs (`MASK`, cutoff 0.35), because blended hair sorts wrongly against itself and the face in a real-time renderer. Parts listed in `blend_parts` stay blended.
- Fixes the mouth, which MakeHuman's assets leave wrong for speech (see below).

## The eyes and the skin

- **The wet line.** A thin strip along each lower lid where it meets the eye, the tear line that makes an eye look wet: an object of its own, `wetline`, about 40 triangles. MakeHuman's lids are not an opening in the mesh, so the margin is found as a camera sees it: rays cast at the face from the front, in columns across each eye, stepping down from the pupil; the first to meet skin before eye marks the lid. Each strip vertex moves with the skin triangle there under every shape key, so it blinks and squints with the lid. The viewer gives it a glossy film that fades up the eye; another glTF viewer shows a faint, glossy strip.
- **Skin maps.** MakeHuman's skins ship a colour map only. The recipe reads its fine detail (the colour minus a 3-pixel blur of it) as a height field and bakes a tangent-space normal map and a roughness map from it, at the colour map's size, as JPEG. They go into the `.glb` as glTF's own `normalTexture` and `metallicRoughnessTexture`, so any viewer uses them; the argus viewer adds generated pores over them. About 4.4 MB more per head.

## The mouth

As MPFB fits them, three things make an open mouth look wrong, and the `mouth` settings correct each:

- **The tongue fills the opening.** MakeHuman's tongue is a dome as tall as the palate, higher than the lower teeth all the way round. The jaw shapes reach it as the jaw's own rotation, so its back half, near the hinge, barely moves when the mouth opens. Seen from the front, the dome still reaches the upper lip. The recipe flattens the rest shape so it lies below the crowns of the lower teeth, and under `jawOpen` moves the whole tongue as its tip moves. `tongueOut` keeps the full, raised shape MPFB gave it.
- **The upper teeth never show.** Their edge sits level with the lip's, while the lower teeth stand clear of the lower lip, so only lower teeth are seen. The recipe lowers the upper teeth.
- **The back of the mouth is lit like a cheek.** The viewer has no shadows. The recipe writes a vertex colour that darkens the head's mouth lining, the molars and the back of the tongue with depth behind the lips. It finds the lining by casting rays forward from the vertices around the mouth: the ones that hit the face are inside.

The lips are slightly parted at rest, and a thin line of teeth shows through. That is MakeHuman's neutral face, not something the recipe adds.

## Licences of what goes into `stock-01`

| Part | Asset | Licence | Stated at |
|---|---|---|---|
| Base mesh, modelling targets | bundled with MPFB (`data/3dobjs/base.obj`, `data/targets/`) | CC0 | file headers ("explicitly released as CC0 in september 2020"); <https://static.makehumancommunity.org/mpfb/faq/can_i_sell_models.html> |
| ARKit face shapes | `faceunits01` pack, by Mika Suominen | CC0 | `packs/faceunits01.json` in the pack (every target); <https://static.makehumancommunity.org/assets/assetpacks.html> ("The assets are shared under CC0") |
| Skin, hair, eyes, eyebrows, eyelashes, teeth, tongue | `makehuman_system_assets` pack | CC0 | `packs/makehuman_system_assets.json` in the pack (all 94 assets); each `.mhmat` / `.mhclo` header; <https://static.makehumancommunity.org/assets/assetpacks.html> ("System assets, shared under CC0") |

MPFB itself is GPL-3.0-or-later. It is the tool that builds the head; none of its code is in the exported model.

Other asset packs on the same site are CC-BY (Hair 02, Hair 03 and others). A preset that uses one must say so in the manifest's provenance, with the author.
