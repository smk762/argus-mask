"""A head preset: the whole recipe ``build_head.py`` builds from.

The same JSON as ``scripts/stock_heads/<id>.json``. Blender's Python has no
pydantic, so ``build_head.py`` keeps its own checks; this model is the stricter
one, applied before a preset reaches Blender, and the tests hold both to the
committed stock presets.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from argus_mask.arkit import ARKIT_52
from argus_mask.faces import MAX_TRIANGLES, WEAK_SCREEN_TRIANGLES
from argus_mask.models import FACE_ID_PATTERN, RESERVED_FACE_IDS, BodyFraming

# The youngest a head may be: 18 years on MakeHuman's scale. Below 0.5 the age macro maps to years as
# 1 + 48 * age, so 18 years is 17/48 (0.35417); this is that, rounded up. build_head.py holds the same.
ADULT_AGE = 0.3542

# The parts a preset names, and MPFB's data directory for each.
PART_DIRS: dict[str, str] = {
    "skin": "skins",
    "eyes": "eyes",
    "eyebrows": "eyebrows",
    "eyelashes": "eyelashes",
    "teeth": "teeth",
    "tongue": "tongue",
    "hair": "hair",
}
OPTIONAL_PARTS = ("hair",)
CLOTHES_DIR = "clothes"
MAX_CLOTHES = 3
# MakeHuman modelling targets a preset may set (CC0, bundled with MPFB): the allow-list in
# modifiers.json, generated from MPFB's own catalogue by scripts/make_modifiers.py. build_head.py reads
# the same file. A preset cannot name any other target, and so no other file.
_CATALOGUE = json.loads(Path(__file__).with_name("modifiers.json").read_text(encoding="utf-8"))
MODIFIERS: dict[str, dict] = {m["name"]: m for m in _CATALOGUE["modifiers"]}
MODIFIER_GROUPS: dict[str, str] = _CATALOGUE["groups"]


def one_way(name: str) -> bool:
    """A target with no opposite: 0 to 1, not -1 to +1."""
    return not MODIFIERS[name]["negative"]


# An asset reference: <part directory>/<asset>/<asset>.<mhmat|mhclo>. No dot-leading names, so no "..".
ASSET_REF = r"^[a-z]+/[A-Za-z0-9][A-Za-z0-9_-]*/[A-Za-z0-9][A-Za-z0-9_-]*\.(mhmat|mhclo)$"

Unit = Annotated[float, Field(ge=0.0, le=1.0)]
AssetRef = Annotated[str, Field(pattern=ASSET_REF)]
ShapeName = Literal[ARKIT_52]  # type: ignore[valid-type]
ModifierName = Literal[tuple(MODIFIERS)]  # type: ignore[valid-type]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Race(_Strict):
    asian: Unit
    caucasian: Unit
    african: Unit


class Phenotype(_Strict):
    """MakeHuman's macro settings, each 0 to 1, except ``age``: it starts at 0.3542, an adult of 18, the youngest a
    head may be."""

    gender: Unit  # 0 female, 1 male
    age: Annotated[float, Field(ge=ADULT_AGE, le=1.0)]
    muscle: Unit
    weight: Unit
    proportions: Unit
    height: Unit
    cupsize: Unit
    firmness: Unit
    race: Race


class Assets(_Strict):
    skin: AssetRef
    eyes: AssetRef
    eyebrows: AssetRef
    eyelashes: AssetRef
    teeth: AssetRef
    tongue: AssetRef
    hair: AssetRef | None = None
    # Worn on top: an outfit, a hat. Fitted like the body parts; MPFB hides the skin under them. Every
    # head is dressed: at least one garment here, and the library checks that one is an outfit.
    clothes: list[AssetRef] = Field(..., max_length=MAX_CLOTHES)

    @field_validator("clothes")
    @classmethod
    def _each_once(cls, value: list[str]) -> list[str]:
        if not value:
            raise ValueError("every head is dressed: choose an outfit")
        if len(set(value)) != len(value):
            raise ValueError("the same clothes are listed twice")
        return value

    def refs(self) -> dict[str, str]:
        """Part to reference, for the body parts this preset uses (not the clothes)."""
        return {part: ref for part in PART_DIRS if (ref := getattr(self, part))}


class Bust(_Strict):
    height_m: float = Field(0.40, ge=0.2, le=0.6)
    half_width_m: float = Field(0.23, ge=0.1, le=0.4)


class Mouth(_Strict):
    tongue_flatten: float = Field(1.0, ge=0.2, le=1.0)
    tongue_drop_mm: float = Field(0.0, ge=0.0, le=10.0)
    upper_teeth_drop_mm: float = Field(0.0, ge=0.0, le=6.0)
    cavity_shade: float | None = Field(None, ge=0.0, le=1.0)


class GarmentColour(_Strict):
    """A garment's colourway (#61), baked into its colour texture at build time.

    ``tint`` keeps the fabric's own shading and detail (one garment, a colour per division); ``solid`` paints it one
    flat colour, which also removes print the texture carries (a logo, an emblem), leaving the shading to the normal
    map and the light.
    """

    colour: str = Field(..., pattern=r"^#[0-9a-fA-F]{6}$")
    mode: Literal["tint", "solid"] = "tint"


class Accessory(_Strict):
    """A small rigid piece the recipe makes and places on the dressed body (#61), riding on one bone: a ``badge`` on
    the chest, collar ``pins`` beside the throat, an ``earpiece`` at the ear. Made from primitives (our own, CC0)."""

    kind: Literal["badge", "pins", "earpiece"]
    side: Literal["left", "right"] = "left"
    colour: str = Field("#c9a227", pattern=r"^#[0-9a-fA-F]{6}$")


class HairColour(_Strict):
    """A colour for the hair, baked into its texture by the recipe (``hair_colour.py``).

    Two pigments, as in hair: ``eumelanin`` (brown to black) and ``pheomelanin`` (red to ginger), each 0 to
    1; neither gives near-white. An optional ``dye`` (``#rrggbb``) is mixed over that by ``dye_strength``.
    ``parts`` says what takes the colour: the hair, and the brows and lashes if listed.
    """

    eumelanin: Unit = 0.0
    pheomelanin: Unit = 0.0
    dye: str | None = Field(None, pattern=r"^#[0-9a-fA-F]{6}$")
    dye_strength: Unit = 0.0
    parts: list[Literal["hair", "eyebrows", "eyelashes"]] = Field(default_factory=lambda: ["hair"], min_length=1)

    @field_validator("dye")
    @classmethod
    def _lower(cls, value: str | None) -> str | None:
        return value.lower() if value else value

    @field_validator("parts")
    @classmethod
    def _parts_once(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value):
            raise ValueError("a part is listed twice")
        return value

    @model_validator(mode="after")
    def _dye_named(self) -> HairColour:
        if self.dye_strength > 0 and not self.dye:
            raise ValueError("a dye strength needs a dye colour")
        return self


class Preset(_Strict):
    id: str = Field(..., pattern=FACE_ID_PATTERN)
    name: str = Field(..., min_length=1, max_length=80)
    phenotype: Phenotype
    assets: Assets
    # Shape the face beyond the phenotype: face shape, chin, nose, lips. 0 leaves it as the phenotype made it.
    targets: dict[ModifierName, Annotated[float, Field(ge=-1.0, le=1.0)]] = Field(default_factory=dict)
    bust: Bust = Field(default_factory=Bust)
    mouth: Mouth = Field(default_factory=Mouth)
    shape_scale: dict[ShapeName, Annotated[float, Field(ge=0.0, le=3.0)]] = Field(default_factory=dict)
    texture_gain: dict[
        Literal["eyes", "eyebrows", "eyelashes", "teeth", "tongue", "hair"], Annotated[float, Field(ge=0.2, le=3.0)]
    ] = Field(default_factory=dict)
    blend_parts: list[Literal["eyebrows", "eyelashes"]] = Field(default_factory=list)
    # None: the hair keeps its texture's own colour.
    hair_colour: HairColour | None = None
    # Colourways for the garments worn, by their reference in assets.clothes.
    garment_colours: dict[str, GarmentColour] = Field(default_factory=dict)
    accessories: list[Accessory] = Field(default_factory=list, max_length=4)
    max_texture_px: int = Field(2048, ge=256, le=2048)
    max_alpha_texture_px: int = Field(1024, ge=256, le=2048)
    max_triangles: int = Field(WEAK_SCREEN_TRIANGLES, ge=1000, le=MAX_TRIANGLES)
    # Framings to build besides the head (#62): "waist" is the same character from the hips up, arms and all, with
    # half as much again of the triangle budget; "full" is all of it, head to shoes (it must wear shoes), with twice
    # the budget. Each is a model of its own beside head.glb.
    framings: list[BodyFraming] = Field(default_factory=list, max_length=2)

    @field_validator("id")
    @classmethod
    def _not_reserved(cls, value: str) -> str:
        if value in RESERVED_FACE_IDS:
            raise ValueError(f"{value!r} is reserved: pick another id")
        return value

    @field_validator("framings")
    @classmethod
    def _each_framing_once(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value):
            raise ValueError("a framing is listed twice")
        return value

    @field_validator("accessories")
    @classmethod
    def _each_place_once(cls, value: list[Accessory]) -> list[Accessory]:
        places = [(a.kind, a.side) for a in value]
        if len(set(places)) != len(places):
            raise ValueError("an accessory is listed twice in the same place")
        return value

    @model_validator(mode="after")
    def _colours_worn(self) -> Preset:
        if stray := sorted(set(self.garment_colours) - set(self.assets.clothes)):
            raise ValueError(f"garment_colours names clothes the preset does not wear: {', '.join(stray)}")
        return self

    @field_validator("targets")
    @classmethod
    def _one_way_targets_are_not_negative(cls, value: dict[str, float]) -> dict[str, float]:
        for name, weight in value.items():
            if one_way(name) and weight < 0:
                raise ValueError(f"{name} goes from 0 to 1")
        return value

    def age_years(self) -> int:
        """MakeHuman's own mapping of the age macro to years."""
        age = self.phenotype.age
        return round(1 + 48 * age if age < 0.5 else 25 + 130 * (age - 0.5))
