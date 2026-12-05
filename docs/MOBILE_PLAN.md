# Flexie Mobile: control your PC from your phone

## 1. Goal
Install an Android app (APK) that talks to Flexie running on your PC, so you can send text or voice commands,
see live status, approve or reject actions, and get notifications from anywhere.

```
Phone (APK / PWA)
   │  HTTPS + WSS (private tunnel, authenticated)
   ▼
Secure gateway on the PC  (new: mobile_gateway)
   │  127.0.0.1 only
   ▼
Existing Flexie: API server :8768 · Web bridge :8766/:8765 · Orchestrator UDP :9887/:9888
```

The phone never talks to the orchestrator directly. A small gateway sits in front of it and is the only
thing reachable from outside.

## 2. What the codebase gives us today (and what blocks mobile)

| Piece | Where | Today | Mobile impact |
|---|---|---|---|
| REST API (FastAPI) | `interface/api_server.py`, port 8768 | Bearer-token auth. Endpoints: `/command`, `/api/flexie/status`, `/jobs`, `/approve`, `/reject`, `/usage`, `/v1/chat/completions` | Good base. Reuse it. |
| Web dashboard | `interface/web_ui_v2.html`, port 8766 | Token injected into the page; Host and Origin allow-listed to localhost | Blocked from the phone by design. |
| WebSocket bridge | `interface/web_ui_bridge.py`, port 8765 | Only accepts Host `localhost:8765`; non-browser clients need `X-Flexie-Token` | Blocked from the phone. |
| Binding | `main.py`, `web_ui_bridge.py` | Everything binds to `127.0.0.1` | Keep that. Don't bind to `0.0.0.0`. |
| Tokens | `utils/udp_auth.py` | Random token generated per run | A phone can't re-pair on every restart, so we need a persistent device credential. |
| Orchestrator control | UDP 9887/9888 | Local only, HMAC token | Leave untouched. |

Keeping the loopback binding is deliberate. Flexie can run commands, drive the browser and read mail,
so exposing it unauthenticated would amount to remote code execution on your PC.

## 3. Phases

### Phase 0: decisions (30 min)
- Network path: **Tailscale** (recommended: private, free, no open ports) vs Cloudflare Tunnel vs a VPS relay.
- App type: start with a **PWA wrapped by Capacitor** (fast). Move to Flutter only if you need richer native UX.
- Security level: **read-only + safe commands first**, with risky actions requiring approval on the phone.

### Phase 1: reach the PC privately (half a day, no code)
1. Install Tailscale on the PC and the phone, signed in to the same account.
2. Note the PC's tailnet name (e.g. `my-pc.tailnet.ts.net`).
3. Use `tailscale serve` to publish the gateway over HTTPS on the tailnet only:
   `tailscale serve --bg https / http://127.0.0.1:8770`
4. Don't use Funnel (public internet) unless you really need it.

Why Tailscale: no port forwarding, end-to-end encrypted, only your own devices can reach it, free HTTPS certificates.

### Phase 2: mobile gateway on the PC (2-3 days)
New file `interface/mobile_gateway.py` (FastAPI, bound to `127.0.0.1:8770`, fronted by Tailscale).

**Responsibilities**
- **Pairing:** a one-time 6-digit code or QR shown on the PC dashboard (Settings > Mobile). The phone submits it and
  receives a long-lived **device token** (random 256-bit, stored hashed on the PC, revocable). This mirrors the existing
  extension pairing in `utils/udp_auth.py`.
- **Auth on every request:** `Authorization: Bearer <device token>`, compared with `hmac.compare_digest`.
  Rate-limit, lock out after repeated failures, log every request.
- **Endpoints for the phone**
  - `POST /m/command`: send text, relayed to the orchestrator over signed UDP (reuse `udp_pack`).
  - `WS /m/stream`: live state, replies, and `SAY:` messages (reuse the bridge's UDP-out listener on 9888).
  - `GET /m/status`, `GET /m/jobs`.
  - `POST /m/approve` and `POST /m/reject`: approve or reject pending actions from the phone.
  - `POST /m/devices/revoke` (PC side) and `GET /m/devices`.
- **Policy layer:** a per-device allow-list of command categories (chat, search, jobs, media, system, shell...).
  Dangerous categories (shell, file delete, mail send, coding agents) default to **requires approval**, delivered as a
  push or in-app prompt. A "panic" switch on the PC disables the gateway instantly.
- **CORS/Host:** allow only the tailnet hostname, never `*`.

Tests: `tests/test_mobile_gateway.py` covering pairing, bad token, revoked device, rate limit, and approval flow
(follow the style of the existing `tests/test_handlers.py`).

### Phase 3: mobile UI (2-4 days)
1. Create `interface/mobile/` with a responsive PWA: chat, voice button, status orb, jobs list, approvals, settings.
   Reuse styling from `web_ui_v2.html` and the orb assets.
2. Add `manifest.json` and a service worker so it installs to the home screen.
3. Voice: use the Web Speech API / Android speech recognition for input and the browser's TTS for replies
   (or stream Flexie's own TTS audio from the gateway later).
4. Reconnect handling: auto-retry WebSocket, queue commands when offline, show "PC offline".

### Phase 4: build the APK (1 day)
1. `npm init` a Capacitor project in `mobile_app/`.
2. `npx cap add android`, point it at the PWA (bundled or via the tailnet URL).
3. Add plugins: Push Notifications, Speech Recognition, Haptics, Secure Storage (keep the device token in the
   Android Keystore, not localStorage).
4. Build: `npx cap sync android` then open in Android Studio, or `./gradlew assembleRelease`; sign with your own keystore.
5. Sideload the APK on your phone (enable "install unknown apps").

### Phase 5: notifications and polish (2-3 days)
- Push through **ntfy** (self-hosted, easy) or Firebase FCM when jobs finish, approvals are needed, or mail arrives.
- Home-screen widget or quick-tile "Ask Flexie".
- Optional: send a photo or file from the phone to the PC, or fetch a screenshot (`captures/` already exists).
- Optional: wake the PC with Wake-on-LAN through the router or a small always-on Raspberry Pi.

### Phase 6: hardening checklist (do before daily use)
- [ ] Gateway binds to `127.0.0.1` only; only Tailscale reaches it.
- [ ] Device tokens are hashed at rest, revocable, and expire after 30 days by default (`FLEXIE_MOBILE_TOKEN_DAYS`).
- [ ] TLS everywhere (Tailscale HTTPS).
- [ ] Approval required for shell, file deletion, mail send, payments, and coding agents.
- [ ] Rate limiting and audit log (`logs/mobile_access.log`) with time, device, command, result.
- [ ] Panic switch and "revoke all devices" button.
- [ ] Lock the Tailscale ACL so only your phone can reach the PC on the gateway port.
- [ ] Don't expose 8765, 8766, 8768 or UDP ports to the tailnet. Only the gateway port.
- [ ] Keep API keys (`.env`) out of the app; the phone never sees them.
- [ ] Android: enable biometric unlock for the app (BiometricPrompt).

## 4. Timeline
| Phase | Effort |
|---|---|
| 1 Tailscale | 0.5 day |
| 2 Gateway | 2-3 days |
| 3 Mobile UI | 2-4 days |
| 4 APK | 1 day |
| 5 Push and polish | 2-3 days |
| 6 Hardening and tests | 1-2 days |
| **MVP (chat + status + approvals, phases 1-4)** | **about 1 week** |

## 5. Alternatives considered
- **Open the existing dashboard on the phone.** Not possible without weakening the Host/Origin protections; avoid it.
- **Telegram or WhatsApp bot as the "mobile app".** Fastest (a few hours) and works over mobile data. Less control
  and less private, since messages pass through a third party. Good as a stopgap.
- **Expose via ngrok or a public URL.** Works but increases attack surface; only OK with strong auth plus approvals.
- **Full native Android port.** Not feasible; Flexie's PC-control features need the PC.

## 6. Suggested first milestone (do this next)
1. Set up Tailscale (Phase 1).
2. Build `mobile_gateway.py` with pairing, `/m/command` and `/m/status`.
3. Open the gateway URL on the phone, test over mobile data.
4. Then wrap in Capacitor and ship the first APK.

---

## 7. Status

| Phase | State |
|---|---|
| 1 Tailscale | Manual step (see below) |
| 2 Gateway | Done: `interface/mobile_gateway.py`, `tests/test_mobile_gateway.py` |
| 3 Phone web app (PWA) | Done: `interface/mobile/`, served by the gateway at `/` |
| 4 APK (Capacitor) | Optional, not started. The PWA installs from Chrome without it. |
| 5 Push notifications | Not started (in-app vibration and notifications only while the app is open) |

### Using it today (no third party: no Tailscale, no tunnel, no cloud relay)
Phone and PC must be on the same Wi-Fi.

**Easiest: just tell Flexie.** Say or type **"mobile mode"** (also: "mobile control mode", "pair my phone",
"connect my phone"). Flexie makes the certificate if needed, starts the gateway and shows the URL plus a one-time
pairing code **on the PC screen only** (never spoken, never saved to chat memory, and redacted from anything a phone
can see). Other commands: **"mobile status"**, **"stop mobile mode"**. The first run also opens the folder holding
`ca.crt` and explains the one-time install on the phone. If your PC's IP changes, Flexie re-issues the server
certificate by itself; the phone keeps trusting the same CA.

The manual commands below do the same thing step by step.

**One-time setup**
1. `python -m interface.mobile_gateway cert` creates a private certificate authority on the PC and an HTTPS certificate
   for the PC's LAN address. The CA is restricted to private IP ranges, so it can never vouch for a public website.
2. Copy `.flexie_mobile_certs/ca.crt` to the phone over a cable, Bluetooth or your own storage (not an open network),
   and install it: Android > Settings > Security & privacy > More security > Encryption & credentials >
   Install a certificate > CA certificate. Optionally compare the fingerprint the command printed.
3. Give the PC a fixed IP in your router (DHCP reservation). If the IP changes, run `cert` again; the phone keeps trusting
   the same CA.
4. Allow Python through Windows Firewall on **Private** networks only when prompted.

**Every time**
1. Start Flexie, then `python -m interface.mobile_gateway serve --lan`.
2. `python -m interface.mobile_gateway pair` prints a one-time code.
3. On the phone open `https://<PC-LAN-IP>:8770`, enter the code, then menu > **Add to Home screen**.

**Safeguards in LAN mode**: HTTPS only (no plain HTTP), clients outside private address ranges are rejected before any
other check, pairing codes are single-use and lock out after 5 failures, tokens are stored hashed, view-only role,
`panic on` switches everything off, and every request is audited in `logs/mobile_access.log`.

**Away from home (mobile data)**: not possible without something reachable from the internet. Self-hosted options, from
safest: (a) run your own WireGuard server on your router and connect the phone to it, then use the same LAN URL;
(b) a small VPS you own acting as the VPN endpoint; (c) port-forwarding the gateway directly (not recommended). None of
these use a third-party service, but (c) exposes the PC to the whole internet.


### Post-quantum and security posture
See `docs/SECURITY_CRYPTO.md`. In short: LAN mode is TLS 1.3 only; run `python -m interface.mobile_gateway security`
to see whether key exchange is classical or hybrid post-quantum (X25519 + ML-KEM-768), and create `.venv-gateway`
(from `requirements-gateway.txt`, on a Python with OpenSSL 3.5+) to enable the hybrid exchange.
