# Flexie: cryptography inventory and quantum-readiness

> Short version: nothing is "unbreakable", and no one can honestly promise that. What you can do is use algorithms with
> a good safety margin, keep secrets short-lived, shrink what an attacker can reach, and be able to swap algorithms
> quickly. This page says exactly what Flexie uses today and what is (and is not) quantum-resistant.

## 1. What a quantum computer actually breaks

| Kind | Examples | Quantum effect | Verdict |
|---|---|---|---|
| Public-key (key exchange, signatures) | RSA, ECDSA, ECDH, X25519, DH | **Broken** by Shor's algorithm | Needs post-quantum replacements (ML-KEM, ML-DSA) |
| Symmetric ciphers | AES-256, ChaCha20 | Grover halves strength (256 -> 128 bit) | **Safe** at 256-bit keys. AES-128 is weaker (64-bit). |
| Hashes / MACs | SHA-256, SHA-512, HMAC-SHA256 | Grover halves preimage strength (256 -> 128 bit) | **Safe** |
| Broken already (classically) | MD5, SHA-1 | Not about quantum | Never for security |

The real near-term risk is **"harvest now, decrypt later"**: someone records encrypted traffic today and decrypts it
when a quantum computer exists. It affects the *key exchange* of anything sent over the network, not the hashes.

## 2. What Flexie uses (inventory, December 2026)

| Where | Algorithm | Purpose | Quantum status |
|---|---|---|---|
| Phone link (`interface/mobile_gateway.py`), key exchange | TLS 1.3, X25519 (classical) **or** X25519+ML-KEM-768 (hybrid) | Session keys | Classical on Python 3.10 / OpenSSL 1.1.1. **Hybrid post-quantum** on a gateway Python with OpenSSL 3.5+ (verified with Chrome 149: `X25519MLKEM768`). |
| Phone link, bulk encryption | AES-256-GCM (TLS 1.3) | Confidentiality | Safe |
| Phone link, certificates | ECDSA P-256, SHA-256, private CA limited to private IP ranges | Server authentication | Classical. Forging needs a quantum computer **at connection time** plus a position on your LAN. Browsers have no post-quantum certificates yet. |
| Device tokens | 256-bit random, stored as SHA-256 | Phone login | Safe. Expire after 30 days (`FLEXIE_MOBILE_TOKEN_DAYS`). |
| Pairing codes | 8 chars (about 40 bits), single use, 5 minutes, lockout after 5 failures | First pairing | Online-guess limited, not an offline-crackable secret |
| Control-plane token (`utils/udp_auth.py`) | 192-bit random, constant-time compare, loopback only | Orchestrator commands | Safe (never leaves the PC) |
| LLM / web APIs (Groq, etc.) | TLS chosen by each provider and by the OS/Python OpenSSL | API calls | Out of Flexie's hands; hybrid PQ needs OpenSSL 3.5+ on the client |
| `memory_*`, `vector_store` | SHA-1, flagged `usedforsecurity=False` | Cache keys / ids only | Not a security use |
| `engines/hash_encoder.py` | MD5, SHA-1, SHA-256, SHA-512, Base64 | A tool the user asks for | Fine; MD5/SHA-1 are labelled non-security |
| Base64 | Encoding | Not encryption | n/a |
| RSA, AES at rest, JWT, bcrypt | **Not used anywhere in the repo** | | |

Gaps worth knowing:
- Secrets are stored in plaintext files protected only by your Windows account (`.env`, `.flexie_udp_token`,
  `.flexie_mobile.json`, `.flexie_mobile_certs/*.key`). All are git-ignored. Disk encryption (BitLocker) is the right control.
- Flexie runs on Python 3.10.9 with **OpenSSL 1.1.1q**, which no longer receives security fixes. Python 3.10 itself reached
  end of life in October 2026.

## 3. Turning on post-quantum key exchange for the phone link

The gateway is a separate process, so it can use a newer Python than the rest of Flexie.

```
py -3.14 -m venv .venv-gateway          # any CPython built with OpenSSL 3.5+
.venv-gateway\Scripts\python -m pip install -r requirements-gateway.txt
python -m interface.mobile_gateway security
```
Flexie uses `.venv-gateway` automatically for "mobile mode". To use another interpreter, set `FLEXIE_MOBILE_PYTHON`.
`security` prints a straight status report. The phone needs a browser that offers ML-KEM (Chrome/Android 131 or newer).

## 4. Roadmap (in order of value)

1. **Done:** TLS 1.3 only in LAN mode, short-lived tokens, hybrid ML-KEM key exchange via `.venv-gateway`, honest `security` report.
2. Move the whole of Flexie to a supported Python (3.12+ with OpenSSL 3.x) and refresh dependencies (section 5).
3. Encrypt secrets at rest with Windows DPAPI instead of plaintext files.
4. Optional: an application-layer pre-shared key (a long secret shown as a QR code on the PC, mixed into the session keys with
   HKDF, like WireGuard's PSK mode). That keeps traffic confidential even if the TLS key exchange is later broken. It is real
   protocol work; it should be designed and reviewed, not improvised.
5. When browsers and OpenSSL support post-quantum certificates (ML-DSA), switch the private CA to them. Keep the code
   crypto-agile: algorithms live in `generate_certs()` and `pq_status()` only.

## 5. Dependency advisories (pip-audit against the installed packages, Dec 2026)

Direct dependencies with known advisories: `pillow` 10.4.0, `pypdf` 6.1.1, `cryptography` 46.0.2, `requests` 2.32.5,
`python-dotenv` 1.0.0, `chromadb` 1.5.5. Common transitive ones: `urllib3` 2.3.0, `starlette` 0.52.1, `aiohttp` 3.13.0.
Upgrade in a clean environment and re-run the test suite:

```
python -m pip install --upgrade pillow pypdf cryptography requests python-dotenv urllib3 starlette aiohttp
python -m pytest tests -q
```
`requirements.txt` has no upper pins for most of these, so a fresh install already resolves newer releases; the advisories
apply to this machine's older installed copies.
