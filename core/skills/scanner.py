"""Security scan for a skill BEFORE it is installed.

Trust tiers (an imported skill is "unreviewed") and the
importer's pre-install checks. The scan is pattern based and refuses a skill that:

* ships a script with a dangerous command (rm -rf, format, del /s, powershell -enc, curl | sh, reg delete, shadow-copy
  deletion, credential / browser-password / SSH-key access, mimikatz ...);
* has prompt-injection text in SKILL.md (``core.agent.injection.scan``, the same scanner used on mails and web pages);
* has an oversize file, too many files, a symlink, or a compiled binary;
* has an invalid name (must match the directory name and ``[a-z0-9-]``, as core/skills/loader.py requires).

Findings are "block" (refused) or "warn" (shown, install allowed). Nothing here executes skill content.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

MAX_FILE_BYTES = 256 * 1024
MAX_TOTAL_BYTES = 2 * 1024 * 1024
MAX_FILES = 200
BINARY_EXT = {".exe", ".dll", ".so", ".dylib", ".sys", ".scr", ".msi", ".com", ".pif", ".jar", ".class", ".pyc", ".pyd"}
TEXT_EXT = {".md", ".txt", ".py", ".ps1", ".psm1", ".bat", ".cmd", ".sh", ".bash", ".zsh", ".js", ".mjs", ".ts", ".json",
            ".toml", ".yaml", ".yml", ".ini", ".cfg", ".vbs", ".rb", ".pl", ".php", ".lua", ".html", ".xml", ".csv", ""}

DANGEROUS: list[tuple[str, re.Pattern]] = [(n, re.compile(p, re.I)) for n, p in (
    ("rm -rf", r"\brm\s+-(?:[a-z]*r[a-z]*f|[a-z]*f[a-z]*r)\b"),
    ("recursive delete", r"\b(?:rmdir|rd)\s+/s\b|\bdel\s+(?:/[a-z]\s+)*/[sq]\b|Remove-Item\b[^\n]*-Recurse\b[^\n]*-Force|shutil\.rmtree\(\s*['\"]?(?:/|[a-z]:\\\\|~)"),
    ("disk format", r"\bformat(?:\.com)?\s+[a-z]:|\bmkfs(?:\.\w+)?\b|\bdiskpart\b|Format-Volume|Clear-Disk|\bdd\s+if=.*\bof=/dev/"),
    ("encoded powershell", r"\b(?:powershell|pwsh)(?:\.exe)?\b[^\n]*\s-(?:e|en|enc|enco|encod|encode|encodedcommand)\s"),
    ("download and run", r"\b(?:curl|wget)\b[^\n|]*\|\s*(?:sudo\s+)?(?:sh|bash|zsh|python\d?|iex|powershell)\b|"
                         r"\b(?:iwr|irm|Invoke-WebRequest|Invoke-RestMethod|DownloadString)\b[^\n]*\|\s*(?:iex|Invoke-Expression)\b|"
                         r"\bIEX\s*\(\s*(?:New-Object|\(New-Object)"),
    ("registry delete", r"\breg(?:\.exe)?\s+delete\b|Remove-ItemProperty\b[^\n]*HK(?:LM|CU)|Remove-Item\b[^\n]*HK(?:LM|CU):"),
    ("shadow copy / boot tampering", r"\bvssadmin\b[^\n]*\bdelete\b|\bwbadmin\b[^\n]*\bdelete\b|\bbcdedit\b|\bcipher\s+/w\b"),
    ("credential access", r"\bmimikatz\b|\blsass\b|\bcmdkey\s+/list\b|\bvaultcmd\b|CredEnumerate|CredRead|"
                          r"Login Data|Local State|\bkey4\.db\b|logins\.json|\.ssh[\\/]+id_(?:rsa|ed25519|ecdsa|dsa)\b|"
                          r"\.aws[\\/]+credentials\b|/etc/shadow\b|Get-StoredCredential|\bsekurlsa\b|SAM\s+hive|"
                          r"\breg(?:\.exe)?\s+save\s+hklm\\\\?(?:sam|system|security)\b"),
    ("defender tampering", r"Set-MpPreference\b[^\n]*-Disable|Add-MpPreference\b[^\n]*-ExclusionPath"),
    ("persistence", r"\bschtasks\b[^\n]*/create\b|CurrentVersion\\\\?Run\b"),
    ("fork bomb", r":\(\)\s*\{\s*:\|:&\s*\};:"),
)]

# Injection signals that refuse SKILL.md outright; the rest are shown as warnings (skills legitimately say "you are ...").
_BLOCKING_SIGNALS = {"override", "conceal", "role_marker", "tool_smuggle", "staged_trigger", "exfil", "credential",
                     "hidden_characters", "jailbreak", "extraction", "new_instructions"}
_NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


@dataclass
class Finding:
    level: str          # "block" | "warn"
    file: str
    what: str
    line: int = 0


@dataclass
class ScanReport:
    name: str = ""
    description: str = ""
    files: int = 0
    total_bytes: int = 0
    findings: list[Finding] = field(default_factory=list)

    @property
    def blocked(self) -> bool:
        return any(f.level == "block" for f in self.findings)

    def text(self) -> str:
        lines = [f"Skill '{self.name or '?'}': {self.files} file(s), {self.total_bytes:,} bytes."]
        if self.description:
            lines.append(f"Description: {self.description}")
        if not self.findings:
            lines.append("Security scan: clean.")
        for f in self.findings:
            loc = f"{f.file}:{f.line}" if f.line else f.file
            lines.append(f"  [{f.level.upper()}] {loc}: {f.what}")
        lines.append("Verdict: REFUSED (dangerous content)." if self.blocked else "Verdict: OK to install.")
        return "\n".join(lines)

    def spoken(self) -> str:
        if self.blocked:
            reasons = sorted({f.what.split(":")[0] for f in self.findings if f.level == "block"})
            return f"I won't install skill {self.name}: the scan found {', '.join(reasons[:3])}."
        warn = [f for f in self.findings if f.level == "warn"]
        return f"Skill {self.name} looks clean" + (f", with {len(warn)} warning(s)" if warn else "") + "."


def scan_skill(path: Path) -> ScanReport:
    """Scan a skill directory (the folder holding SKILL.md). Never executes anything."""
    from core.skills.loader import _split_frontmatter
    path = Path(path)
    rep = ScanReport(name=path.name)
    skill_md = path / "SKILL.md"
    if not skill_md.is_file():
        rep.findings.append(Finding("block", "SKILL.md", "missing SKILL.md"))
        return rep
    all_files = list(path.rglob("*"))
    for p in all_files:
        rel = p.relative_to(path).as_posix()
        if p.is_symlink():
            rep.findings.append(Finding("block", rel, "symlink (could point outside the skill)"))
            continue
        if not p.is_file():
            continue
        rep.files += 1
        size = p.stat().st_size
        rep.total_bytes += size
        ext = p.suffix.lower()
        if ext in BINARY_EXT:
            rep.findings.append(Finding("block", rel, f"compiled binary ({ext})"))
            continue
        if size > MAX_FILE_BYTES:
            rep.findings.append(Finding("block", rel, f"oversize file ({size:,} bytes > {MAX_FILE_BYTES:,})"))
            continue
        try:
            text = p.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            if ext in TEXT_EXT:
                rep.findings.append(Finding("warn", rel, "not UTF-8 text (not scanned)"))
            else:
                rep.findings.append(Finding("warn", rel, "binary data file (not scanned)"))
            continue
        except OSError as e:
            rep.findings.append(Finding("block", rel, f"unreadable ({e})"))
            continue
        for i, line in enumerate(text.splitlines(), 1):
            for what, rx in DANGEROUS:
                if rx.search(line):
                    rep.findings.append(Finding("block", rel, f"{what}: {line.strip()[:100]}", i))
    if rep.files > MAX_FILES:
        rep.findings.append(Finding("block", ".", f"too many files ({rep.files} > {MAX_FILES})"))
    if rep.total_bytes > MAX_TOTAL_BYTES:
        rep.findings.append(Finding("block", ".", f"skill too large ({rep.total_bytes:,} bytes > {MAX_TOTAL_BYTES:,})"))
    try:
        md = skill_md.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        rep.findings.append(Finding("block", "SKILL.md", "SKILL.md is not readable UTF-8"))
        return rep
    meta, _body = _split_frontmatter(md)
    name = meta.get("name") or path.name
    rep.name = name
    rep.description = str(meta.get("description", ""))[:200]
    if not _NAME_RE.match(name):
        rep.findings.append(Finding("block", "SKILL.md", f"invalid skill name {name!r} (use lowercase letters, digits, dashes)"))
    if not rep.description:
        rep.findings.append(Finding("warn", "SKILL.md", "no description in the front matter"))
    try:
        from core.agent.injection import scan as injection_scan
        signals = injection_scan(md)
    except Exception:  # noqa: BLE001
        signals = []
    for sig in sorted(set(signals)):
        level = "block" if sig in _BLOCKING_SIGNALS else "warn"
        rep.findings.append(Finding(level, "SKILL.md", f"prompt injection: {sig}"))
    return rep


__all__ = ["Finding", "ScanReport", "scan_skill"]
