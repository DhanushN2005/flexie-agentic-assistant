"""Edit a saved 3D model by voice instead of making a new one.

Pure functions (no I/O) so they are easy to test; core/features/model3d.py wires them to voice and files.

    apply_edit(spec, text) -> (new_spec, summary) | None      None = not a simple edit: ask the AI (EDIT_PROMPT)

Simple edits, done without any AI:
    colours   "change the colour white to black"   every part whose colour reads as white becomes black
              "make the fins red", "paint the engines gold", "make it blue"   only the parts named (or all)
    size      "make it bigger / smaller / twice as big / half the size / 50% bigger / taller / shorter / wider"
    remove    "remove the fins", "delete the lamp"   (at least one part always stays)
"""
from __future__ import annotations

import copy
import re

from core import modeling3d as m3d

# colour words -> hex (a superset of the engine's names) and a palette for "what colour is this part"
COLORS = dict(m3d._NAMED_COLORS)
COLORS.update({"navy": "#1a237e", "cream": "#fff8e1", "beige": "#d7ccc8", "maroon": "#800000", "cyan": "#00bcd4",
               "lime": "#7cb342", "olive": "#808000", "dark grey": "#424242", "dark gray": "#424242",
               "light grey": "#d0d0d0", "light gray": "#d0d0d0", "light blue": "#81d4fa", "dark blue": "#0d47a1",
               "dark green": "#1b5e20", "light green": "#a5d6a7", "dark red": "#8b0000", "magenta": "#d81b60",
               "violet": "#8e24aa", "copper": "#b87333", "bronze": "#cd7f32", "chrome": "#dfe3e8"})
_PALETTE = {"white": "#f2f2f2", "black": "#1a1a1a", "grey": "#9e9e9e", "silver": "#c0c0c0", "red": "#d32f2f",
            "orange": "#f57c00", "yellow": "#fbc02d", "green": "#388e3c", "blue": "#1976d2", "purple": "#7b1fa2",
            "pink": "#ec407a", "brown": "#795548", "gold": "#d4af37", "teal": "#00897b", "cream": "#fff8e1",
            "slate": "#455a64", "charcoal": "#37474f"}
_SAME = {"gray": "grey", "dark grey": "grey", "dark gray": "grey", "light grey": "silver", "light gray": "silver",
         "chrome": "silver", "navy": "blue", "dark blue": "blue", "light blue": "blue", "cyan": "teal", "violet": "purple",
         "magenta": "pink", "maroon": "red", "dark red": "red", "lime": "green", "olive": "green", "dark green": "green",
         "light green": "green", "beige": "brown", "copper": "orange", "bronze": "brown"}
_PALETTE_FAMILY = {"slate": "grey", "charcoal": "grey"}
_COLOR_RX = "|".join(sorted((re.escape(c) for c in COLORS), key=len, reverse=True))


def _rgb(h: str):
    return tuple(int(h[i:i + 2], 16) for i in (1, 3, 5))


def color_family(hexc: str) -> str:
    """The plain colour word a part's colour reads as (nearest of the palette)."""
    r, g, b = _rgb(hexc)
    best = min(_PALETTE, key=lambda n: sum((x - y) ** 2 for x, y in zip(_rgb(_PALETTE[n]), (r, g, b), strict=False)))
    return _PALETTE_FAMILY.get(best, best)


def _family(word: str) -> str:
    word = word.lower().strip()
    return _SAME.get(word, word)


def _tokens(name: str) -> set[str]:
    words = re.findall(r"[a-z]+", re.sub(r"([a-z])([A-Z])", r"\1 \2", name).lower().replace("_", " "))
    return {_stem(w) for w in words}


def _stem(w: str) -> str:
    w = w.lower()
    if len(w) > 4 and w.endswith("ies"):
        return w[:-3] + "y"                                             # batteries -> battery
    if len(w) > 4 and re.search(r"(?:ch|sh|ss|x|z)es$", w):
        return w[:-2]                                                   # boxes -> box, glasses -> glass
    if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
        return w[:-1]                                                   # engines -> engine, fins -> fin
    return w


_WHOLE = re.compile(r"^(?:it|its|everything|all|all of it|the whole thing|the whole model|the model|the 3d model|"
                    r"the whole \w+|the entire \w+|this|that)$", re.I)
_FILLER = {"the", "a", "an", "all", "its", "of", "and", "both", "part", "parts", "colour", "color", "to", "into", "in"}


def match_parts(spec: dict, words: str) -> list[int] | None:
    """Indexes of the parts a phrase names ('the fins', 'engines and nose'); None when it means the whole model."""
    words = words.strip().lower()
    name_words = {_stem(w) for w in re.findall(r"[a-z]+", spec.get("name", "").lower())}
    if not words or _WHOLE.match(words):
        return None
    wanted = {_stem(w) for w in re.findall(r"[a-z]+", words)} - {_stem(f) for f in _FILLER}
    if not wanted or wanted <= name_words:                              # "make the rocket black" = whole model
        return None
    def head(name: str) -> str:                                        # "engine_skirt" is a skirt, "engine0" an engine
        words = re.findall(r"[a-z]+", re.sub(r"([a-z])([A-Z])", r"\1 \2", name).lower().replace("_", " "))
        return _stem(words[-1]) if words else ""
    exact = [i for i, p in enumerate(spec["parts"]) if head(p["name"]) in wanted]
    return exact or [i for i, p in enumerate(spec["parts"]) if wanted & _tokens(p["name"])]


def _scale_part(p: dict, k: list[float]) -> None:
    """Scale one part by (kx, ky, kz) about the world origin (positions and the part's own shape)."""
    p["position"] = [round(p["position"][i] * k[i], 5) for i in range(3)]
    if k[0] == k[1] == k[2]:
        u = k[0]
        p["size"] = {key: round(v * u, 5) for key, v in p["size"].items()}
        if "profile" in p:
            p["profile"] = [[round(r * u, 5), round(y * u, 5)] for r, y in p["profile"]]
        if "points" in p:
            p["points"] = [[round(a * u, 5), round(b * u, 5)] for a, b in p["points"]]
    else:
        old = p.get("scale", [1.0, 1.0, 1.0])
        p["scale"] = [round(old[i] * k[i], 5) for i in range(3)]


_NUMWORD = {"twice": 2.0, "double": 2.0, "two times": 2.0, "triple": 3.0, "three times": 3.0, "half": 0.5}


def _size_factor(text: str) -> list[float] | None:
    t = text.lower()
    m = re.search(r"(\d+(?:\.\d+)?)\s*(?:x|times)\b", t)
    k = float(m.group(1)) if m else None
    m = re.search(r"(\d+(?:\.\d+)?)\s*%\s*(bigger|larger|smaller|taller|shorter|wider|narrower)", t)
    if m:
        k = 1 + float(m.group(1)) / 100 * (1 if m.group(2) in ("bigger", "larger", "taller", "wider") else -1)
    for w, v in _NUMWORD.items():
        if re.search(rf"\b{w}\b", t):
            k = v
    if k is None:
        if re.search(r"\b(?:much\s+|a\s+lot\s+)(?:bigger|larger|taller|wider)\b", t):
            k = 1.6
        elif re.search(r"\b(?:bigger|larger|taller|wider|longer|enlarge|grow)\b", t):
            k = 1.25
        elif re.search(r"\b(?:much\s+|a\s+lot\s+)(?:smaller|shorter|narrower)\b", t):
            k = 0.6
        elif re.search(r"\b(?:smaller|shorter|narrower|shrink|thinner)\b", t):
            k = 0.8
    if k is None or not (0.05 <= k <= 20):
        return None
    if re.search(r"\b(?:taller|shorter|height)\b", t):
        return [1.0, k, 1.0]
    if re.search(r"\b(?:wider|narrower|thinner|fatter)\b", t):
        return [k, 1.0, k]
    return [k, k, k]


def apply_edit(spec: dict, text: str):
    """(new spec, what changed) for a simple edit, or None when the request needs the AI."""
    spec = copy.deepcopy(m3d.validate_spec(spec))
    low = re.sub(r"\s+", " ", (text or "").lower()).strip(" .!?")
    low = re.sub(r"^(?:hey\s+|ok\s+)?(?:flexi(?:e|ee)?\W*\s*)?(?:please\s+|can you\s+|could you\s+)*", "", low)

    # 1. colour A -> colour B: "change the colour white to black", "turn the white parts black", "replace white with red"
    m = re.search(rf"\b(?:from\s+)?(?P<a>{_COLOR_RX})\b(?:\s+(?:colou?r|parts?|bits?|areas?|ones?))?\s+(?:to|into|with|for)\s+"
                  rf"(?:(?:the|a)\s+)?(?P<b>{_COLOR_RX})\b", low)
    if not m:
        m = re.search(rf"\b(?:turn|make|paint|change)\s+(?:all\s+)?(?:the\s+)?(?P<a>{_COLOR_RX})\s+(?:parts?|bits?|ones?)\s+"
                      rf"(?P<b>{_COLOR_RX})\b", low)
    if m and re.search(r"\b(?:change|turn|make|switch|replace|swap|paint|recolou?r|colou?r)\b", low):
        fam = _family(m.group("a"))
        new = COLORS[m.group("b")]
        hit = [p for p in spec["parts"] if color_family(p["color"]) == fam]
        if not hit:
            return spec, f"Nothing in it is {m.group('a')}, so I didn't change anything."
        for p in hit:
            p["color"] = new
        return spec, f"Changed {len(hit)} {m.group('a')} part{'s' if len(hit) != 1 else ''} to {m.group('b')}."

    # 2. "make the fins red", "paint the engines gold", "make it blue", "colour the nose and fins silver"
    m = re.search(rf"\b(?:make|paint|colou?r|turn|change|set|recolou?r)\s+(?P<what>.+?)\s+(?:to\s+|into\s+|in\s+)?"
                  rf"(?:the\s+colou?r\s+|colou?r\s+)?(?:(?:a|the)\s+)?(?P<b>{_COLOR_RX})(?:\s+colou?r(?:ed)?)?$", low)
    if m:
        what = re.sub(r"\s+(?:colou?r|colou?rs)$", "", m.group("what").strip())
        what = re.sub(r"^(?:the\s+)?colou?r\s+of\s+", "", what)
        idx = match_parts(spec, what)
        if idx is not None and not idx:
            return None                                                 # parts it doesn't know by that name: AI
        targets = range(len(spec["parts"])) if idx is None else idx
        for i in targets:
            spec["parts"][i]["color"] = COLORS[m.group("b")]
        n = len(list(targets)) if idx is not None else len(spec["parts"])
        return spec, (f"Made the whole model {m.group('b')}." if idx is None
                      else f"Made {n} part{'s' if n != 1 else ''} ({what}) {m.group('b')}.")

    # 3. remove parts: "remove the fins", "delete the lamp", "take off the engines"
    m = re.match(r"^(?:remove|delete|drop|hide|take\s+(?:off|away|out))\s+(?P<what>.+)$", low)
    if m:
        idx = match_parts(spec, m.group("what"))
        if idx is None or (idx and len(idx) >= len(spec["parts"])):
            return spec, "That would remove every part, so I left it as it is."
        if not idx:
            return None
        if len(idx) >= len(spec["parts"]):
            return spec, "That would remove every part, so I left it as it is."
        names = sorted({re.sub(r"\d+$", "", spec["parts"][i]["name"]).replace("_", " ") for i in idx})
        spec["parts"] = [p for i, p in enumerate(spec["parts"]) if i not in set(idx)]
        return spec, f"Removed {len(idx)} part{'s' if len(idx) != 1 else ''}: {', '.join(names)}."

    # 4. size of the whole model
    if re.search(r"\b(?:make|scale|resize|enlarge|shrink|grow)\b", low) and \
            re.match(r"^(?:make|scale|resize|enlarge|shrink|grow)\s+(?:it|the\s+(?:whole\s+)?(?:model|thing|\w+)|everything)?\b", low):
        k = _size_factor(low)
        if k:
            for p in spec["parts"]:
                _scale_part(p, k)
            word = {True: "bigger", False: "smaller"}[max(k) > 1] if len(set(k)) == 1 else \
                ("taller" if k[1] > 1 else "shorter") if k[0] == 1 else ("wider" if k[0] > 1 else "narrower")
            factor = max(k) if max(k) > 1 else min(k)
            return spec, f"Made it {word} (x{factor:g})."
    return None


EDIT_PROMPT = """You are editing an existing 3D model. Change ONLY what the user asks; keep every other part exactly as
it is (same names, shapes, sizes, positions, colours). Same JSON format and shape rules as when it was designed:
{rules}
The user's change: {change}
Current model JSON:
{spec}
Reply with ONLY the complete updated JSON object, nothing else."""
