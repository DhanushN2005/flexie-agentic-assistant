"""Real 3D molecules for Flexie's 3D feature: "create a 3d molecule of paracetamol".

Where the structure comes from (never invented coordinates):
    1. PubChem's 3D conformer for the name (public chemistry data; only the molecule name is sent)
    2. otherwise the AI gives only the SMILES string (small and local models know SMILES for common molecules) and
       RDKit builds the 3D shape (adds hydrogens, embeds, relaxes with MMFF)
    3. a SMILES typed or spoken directly ("molecule of CC(=O)Nc1ccc(O)cc1") skips the AI

The result is a scene spec for core/modeling3d.py: ball-and-stick, CPK / Jmol colours, every atom labelled (C1, N1,
O2 ...), single / double / triple bonds drawn as one / two / three sticks, each bond half in each atom's colour, and an
info block (formula, weight, element key) that the viewer shows instead of a plain part list.
"""
from __future__ import annotations

import logging
import re
from collections import Counter

import numpy as np

logger = logging.getLogger("Flexie.Molecule3D")

PUBCHEM = "https://pubchem.ncbi.nlm.nih.gov/rest/pug/compound/name/{}/SDF"
TIMEOUT = 12

# CPK / Jmol colours and display radii (ball-and-stick, roughly 0.3 x covalent radius scale)
ELEMENTS = {
    "H": ("Hydrogen", "#ffffff", 0.25), "C": ("Carbon", "#909090", 0.38), "N": ("Nitrogen", "#3050f8", 0.36),
    "O": ("Oxygen", "#ff0d0d", 0.35), "F": ("Fluorine", "#90e050", 0.32), "Cl": ("Chlorine", "#1ff01f", 0.42),
    "Br": ("Bromine", "#a62929", 0.47), "I": ("Iodine", "#940094", 0.53), "S": ("Sulfur", "#ffff30", 0.45),
    "P": ("Phosphorus", "#ff8000", 0.45), "B": ("Boron", "#ffb5b5", 0.38), "Si": ("Silicon", "#f0c8a0", 0.45),
    "Na": ("Sodium", "#ab5cf2", 0.5), "K": ("Potassium", "#8f40d4", 0.55), "Ca": ("Calcium", "#3dff00", 0.5),
    "Mg": ("Magnesium", "#8aff00", 0.48), "Fe": ("Iron", "#e06633", 0.48), "Zn": ("Zinc", "#7d80b0", 0.46),
    "Cu": ("Copper", "#c88033", 0.46), "Li": ("Lithium", "#cc80ff", 0.45),
}
_DEFAULT = ("Other", "#ff1493", 0.4)
BOND_RADIUS = 0.09


class MoleculeError(RuntimeError):
    """No trustworthy structure could be found or built."""


# ------------------------------------------------------------------------------------------------ sources
def _rdkit():
    try:
        from rdkit import Chem, RDLogger
        from rdkit.Chem import AllChem, Descriptors, rdMolDescriptors
        RDLogger.DisableLog("rdApp.*")
        return Chem, AllChem, Descriptors, rdMolDescriptors
    except Exception:  # noqa: BLE001
        return None


def from_pubchem(name: str):
    """RDKit molecule with 3D coordinates and hydrogens, or None (offline, unknown name, no 3D record)."""
    rd = _rdkit()
    if rd is None or not name:
        return None
    Chem, AllChem = rd[0], rd[1]
    from urllib.parse import quote

    import requests
    for record in ("3d", "2d"):
        try:
            r = requests.get(PUBCHEM.format(quote(name.strip())), params={"record_type": record}, timeout=TIMEOUT)
        except Exception as e:  # noqa: BLE001
            logger.info("pubchem unreachable: %s", type(e).__name__)
            return None
        if r.status_code != 200 or "V2000" not in r.text and "V3000" not in r.text:
            continue
        mol = Chem.MolFromMolBlock(r.text.split("$$$$")[0], removeHs=False)
        if mol is None:
            continue
        if record == "2d":                                       # only a flat record: build a real 3D shape
            mol = _embed(Chem.AddHs(mol, addCoords=True), AllChem)
        return mol
    return None


def _embed(mol, AllChem):
    if AllChem.EmbedMolecule(mol, randomSeed=7) != 0:
        if AllChem.EmbedMolecule(mol, randomSeed=7, useRandomCoords=True) != 0:
            raise MoleculeError("RDKit could not build a 3D shape for it")
    try:
        AllChem.MMFFOptimizeMolecule(mol, maxIters=500)
    except Exception:  # noqa: BLE001
        pass
    return mol


def from_smiles(smiles: str):
    rd = _rdkit()
    if rd is None:
        raise MoleculeError("RDKit isn't installed, so I can only use PubChem's 3D structures")
    Chem, AllChem = rd[0], rd[1]
    mol = Chem.MolFromSmiles(smiles.strip())
    if mol is None:
        raise MoleculeError("that SMILES string isn't a valid molecule")
    if mol.GetNumAtoms() > 150:
        raise MoleculeError("that molecule is too large to draw atom by atom")
    return _embed(Chem.AddHs(mol), AllChem)


SMILES_PROMPT = """You are a chemistry assistant. Give the SMILES string of this molecule.
Rules: reply with ONLY the SMILES on one line - no name, no explanation, no quotes, no code block.
Use the most common neutral form. If you are not sure what molecule it is, reply exactly: UNKNOWN
Examples:
water -> O
ethanol -> CCO
caffeine -> CN1C=NC2=C1C(=O)N(C(=O)N2C)C
paracetamol -> CC(=O)NC1=CC=C(C=C1)O
Molecule: """

_SMILES_RX = re.compile(r"^[A-Za-z0-9@+\-\[\]\(\)=#$%/\\.:*]+$")


def looks_like_smiles(text: str) -> bool:
    t = (text or "").strip()
    return bool(t) and " " not in t and bool(_SMILES_RX.match(t)) and bool(re.search(r"[=#()\[\]]|[a-z]\d|\d[A-Za-z]|^[A-Z][a-z]?[A-Z]", t))


def smiles_from_ai(brain, name: str) -> str | None:
    if brain is None:
        return None
    try:
        reply = brain.ask(SMILES_PROMPT + name, use_rag=False, max_tokens=200) or ""
    except Exception as e:  # noqa: BLE001
        logger.info("smiles request failed: %s", e)
        return None
    for line in reply.strip().strip("`").splitlines():
        cand = line.strip().strip("`'\" ").split()[-1] if line.strip() else ""
        if cand.upper() == "UNKNOWN":
            return None
        if cand and _SMILES_RX.match(cand) and _rdkit() and _rdkit()[0].MolFromSmiles(cand) is not None:
            return cand
    return None


# ------------------------------------------------------------------------------------------------ scene
def _perpendicular(mol, conf, i, j, d):
    """A direction perpendicular to bond i-j, lying in the plane of a neighbouring atom (so double bonds sit flat
    in a ring or along a carbonyl like in textbooks)."""
    for a, b in ((i, j), (j, i)):
        for nb in mol.GetAtomWithIdx(a).GetNeighbors():
            k = nb.GetIdx()
            if k != b:
                v = np.array(conf.GetAtomPosition(k)) - np.array(conf.GetAtomPosition(a))
                p = v - d * float(np.dot(v, d))
                if np.linalg.norm(p) > 1e-6:
                    return p / np.linalg.norm(p)
    ref = np.array([0, 0, 1.0]) if abs(d[2]) < 0.9 else np.array([1.0, 0, 0])
    p = np.cross(d, ref)
    return p / np.linalg.norm(p)


def scene(mol, title: str, source: str) -> dict:
    """Ball-and-stick scene spec (validated by core.modeling3d) for an RDKit molecule with 3D coordinates."""
    rd = _rdkit()
    if rd is not None:                                           # rings as alternating single / double (textbook)
        try:
            mol = rd[0].Mol(mol)
            rd[0].Kekulize(mol, clearAromaticFlags=True)
        except Exception:  # noqa: BLE001
            pass
    conf = mol.GetConformer()
    pos = np.array([list(conf.GetAtomPosition(i)) for i in range(mol.GetNumAtoms())], float)
    pos -= pos.mean(0)
    if len(pos) >= 3:                                            # turn it so its widest face looks at the viewer:
        _u, _s, vt = np.linalg.svd(pos, full_matrices=False)     # longest spread -> x, next -> y, thinnest -> z
        if np.linalg.det(vt) < 0:
            vt[2] *= -1
        pos = pos @ vt.T
    symbols = [a.GetSymbol() for a in mol.GetAtoms()]
    counts = Counter(symbols)
    seen: Counter = Counter()
    labels = []
    for s in symbols:
        seen[s] += 1
        labels.append(f"{s}{seen[s]}")
    parts = []
    for i, s in enumerate(symbols):
        name, color, radius = ELEMENTS.get(s, _DEFAULT)
        parts.append({"name": f"atom_{labels[i]}", "label": labels[i], "group": s, "shape": "sphere",
                      "size": {"radius": radius}, "position": [round(float(x), 4) for x in pos[i]], "color": color,
                      "detail": "low"})
    n_bonds = 0
    for b in mol.GetBonds():
        i, j = b.GetBeginAtomIdx(), b.GetEndAtomIdx()
        order = b.GetBondTypeAsDouble()
        sticks = 3 if order >= 3 else 2 if order >= 2 else 1           # aromatic 1.5 drawn as single
        a, c = pos[i], pos[j]
        d = (c - a) / np.linalg.norm(c - a)
        off = _perpendicular(mol, conf, i, j, d) * 0.13
        shifts = [0.0] if sticks == 1 else [-0.5, 0.5] if sticks == 2 else [-1.0, 0.0, 1.0]
        r = BOND_RADIUS if sticks == 1 else BOND_RADIUS * 0.7
        mid = (a + c) / 2
        for k in shifts:
            for end, half, atom in ((a, "a", i), (c, "b", j)):          # half the stick in each atom's colour
                parts.append({"name": f"bond_{labels[i]}_{labels[j]}_{half}", "shape": "rod", "nolabel": True,
                              "detail": "low",
                              "group": "bond", "size": {"radius": r}, "color": ELEMENTS.get(symbols[atom], _DEFAULT)[1],
                              "from": [round(float(x), 4) for x in end + off * k],
                              "to": [round(float(x), 4) for x in mid + off * k]})
        n_bonds += 1
    formula, weight = "", None
    if rd:
        formula = rd[3].CalcMolFormula(mol)
        weight = round(float(rd[2].MolWt(mol)), 2)
    order = sorted(counts, key=lambda e: (e != "C", e != "H", e))       # Hill order: C, H, then alphabetical
    legend = [{"key": e, "label": f"{e}  {ELEMENTS.get(e, _DEFAULT)[0]}", "color": ELEMENTS.get(e, _DEFAULT)[1],
               "count": counts[e]} for e in order]
    subtitle = f"{formula} · {mol.GetNumAtoms()} atoms · {n_bonds} bonds" + (f" · {weight} g/mol" if weight else "")
    return {"name": title, "parts": parts, "kind": "molecule",
            "info": {"subtitle": subtitle + f" · {source}", "labels": True, "legend": legend, "floor": False},
            "_summary": {"formula": formula, "atoms": dict(counts), "bonds": n_bonds, "weight": weight}}


def describe(summary: dict) -> str:
    names = {e: ELEMENTS.get(e, _DEFAULT)[0].lower() for e in summary["atoms"]}
    order = sorted(summary["atoms"], key=lambda e: (e != "C", e != "H", e))
    atoms = ", ".join(f"{summary['atoms'][e]} {names[e]}" for e in order)
    return f"{summary['formula']}: {atoms} atoms, {summary['bonds']} bonds"


def build(subject: str, brain=None):
    """(spec, how) for a molecule request, or raise MoleculeError with a reason to say."""
    subject = (subject or "").strip()
    if looks_like_smiles(subject):
        return scene(from_smiles(subject), "molecule", "built from your SMILES"), "from your SMILES"
    mol = from_pubchem(subject)
    if mol is not None:
        return scene(mol, subject, "3D structure from PubChem"), "3D structure from PubChem"
    smi = smiles_from_ai(brain, subject)
    if smi:
        return scene(from_smiles(smi), subject, f"built by RDKit from SMILES {smi}"), "AI gave the SMILES, RDKit built the 3D shape"
    if _rdkit() is None:
        raise MoleculeError("I couldn't reach PubChem and RDKit isn't installed to build it offline")
    raise MoleculeError(f"I couldn't find a molecule called {subject}")
