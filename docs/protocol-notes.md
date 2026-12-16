# Protocol notes

A living record of observed MusicCast / YXC behaviour.

> **Provisional.** Much of what follows is inferred from Yamaha's published YXC
> HTTP API specification and from how controllers respond to our emulator — not
> from a captured conversation with real hardware. Statements are tagged:
>
> - **[spec]** — from Yamaha's published YXC documentation
> - **[observed]** — seen in a capture from real hardware, with the model noted
> - **[assumed]** — our best guess, not yet verified against anything
>
> Every **[assumed]** here is a place CastBridge might be wrong.

## Capture log

Add a row per capture session:

| Date | Receiver model | Firmware | Fixture | Transport | Container | Bitrate | Notes |
|---|---|---|---|---|---|---|---|
| 2026-08-01 | RX-V6A | 1.77 (netmodule 2303) | `reference/rx-v6a/` | — | — | — | Control-plane ground truth (YXC responses captured from the live device) |
| 2026-08-02 | RX-V6A | 1.77 | `reference/link-audio-1khz/` | Link (MCST/UDP) | encrypted | ~230 kbit/s | Known-plaintext (1 kHz sine) ciphertext vector; stream proven encrypted, per-session keystream |
| 2026-12-16 | RX-V6A | 1.77 | `reference/link-audio-1khz/` | Link (MCST/UDP) | AES-128-CBC → WavPack (hybrid lossy) | — | **Decrypted** (840/840 packets) with the secret from RX-V681 fw 2.86. The vector decodes to **digital silence**, not the tone (see [Link audio encryption](#link-audio-encryption--solved-2026-12-16)) |
| 2026-12-16 | RX-V6A | 1.80 (netmodule 2415) | — (program audio, not committed) | Link (MCST/UDP) | AES-128-CBC → WavPack (hybrid lossy) | ~170–270 kbit/s | Live captures from a host with **no** YXC server on port 80: group formed and streamed (port-80 fetch not required). All 607 packets decrypted to real audio. Showed the full teardown needs `setServerInfo {"group_id": ""}` |

## Discovery

**[spec]** MusicCast devices are UPnP MediaRenderers announced over SSDP on
`239.255.255.250:1900`.

**[assumed]** The Yamaha SSDP extension headers are:

```
X-YXC-VERSION: 2.00
X-YXC-MODEL: WX-010
X-YXC-CONTROLURL: http://<ip>:<port>/YamahaExtendedControl/v1/
X-YXC-API-VERSION: 2.00
```

These come from the project specification in issue #1 and have **not** been
confirmed against a real device advertisement. The exact header set is the
first thing to verify from a capture — if the master ignores CastBridge
entirely despite seeing its SSDP traffic, suspect these.

**[observed]** (RX-V6A, fw 1.77) A real MusicCast device serves its UPnP
descriptor on a **separate port** from YXC — YXC on 80, the descriptor on
**49154** — advertised via the SSDP `LOCATION` header. `/MediaRenderer/desc.xml`
returns 404 on port 80. CastBridge instead serves the descriptor on its own YXC
port and advertises a matching `LOCATION`, which is self-consistent and
fetchable; the split is a Yamaha implementation detail, not a requirement.

**[observed]** (RX-V6A, fw 1.77) The `yamaha:X_device` block carries the YXC
control URL in **`X_yxcControlURL`** (not `X_controlURL`) alongside an
**`X_yxcVersion`** string (the net-module firmware version, e.g. `"2303    "`).
The real block also lists a second, legacy `X_YamahaRemoteControl` service
(`X_controlURL: /YamahaRemoteControl/ctrl`, the YNCA endpoint) and a
`dlna:X_DLNADOC` element. CastBridge now emits `X_yxcControlURL` + `X_yxcVersion`
(previously `X_controlURL` + an unserved `X_unitDescURL`); it deliberately does
**not** advertise the legacy YNCA service, which it does not implement.

## Control API

**[spec]** YXC is served under `/YamahaExtendedControl/v1/`. CastBridge also
answers on the shorter `/v1/` prefix, since both appear in the wild.

**[spec]** Errors are returned as HTTP 200 with a non-zero `response_code` in
the JSON body:

| Code | Meaning |
|---|---|
| 0 | success |
| 1 | initializing |
| 2 | internal error |
| 3 | invalid request (unknown path) |
| 4 | invalid parameter |
| 5 | guarded — understood but cannot comply |
| 6 | timeout |
| 99 | firmware updating |

**[spec]** `getFeatures` must advertise the `mc_link` input and a `distribution`
block, or a master will not offer the device as a groupable room.

**[observed]** (RX-V6A, fw 1.77) `distribution_enable` is reported in
**`main/getStatus`**, not in `getFeatures` — the flag lives in zone status. On
the real device it is **`true` even at idle** (role `none`): it means "this zone
has distribution enabled", not "currently distributing". CastBridge instead
flips it true only while grouped, so it reads `false` before a session. The
grouping capability the master actually reads is `getFeatures` →
`system.input_list[mc_link].distribution_enable` (hardcoded true), so this
divergence is likely cosmetic — but it is a candidate follow-up if a master ever
declines to offer CastBridge while idle.

**[observed]** (RX-V6A, fw 1.77) CastBridge's `getFeatures.distribution` shape
matches real hardware: `version`, `compatible_client`, `client_max`,
`server_zone_list`, `mc_surround`. Value differences are legitimate role/model
differences — the AVR is a master with two zones and surround-pairing roles;
CastBridge is a single-zone client. Only `mc_surround.version` was added to match.

**[observed]** (RX-V6A, fw 1.77) `dist/getDistributionInfo` also returns
`build_disable`, `audio_dropout`, and an `mc_surround` sub-object
(`{id, role, status, build_disable}`).

The redacted real `getDeviceInfo` / `getFeatures` / `getNetworkStatus` /
`getDistributionInfo` responses live under [`reference/rx-v6a/`](../reference/rx-v6a/)
as ground truth. They carry AVR-specific fields (tuner, streaming services, zone
menus/scenes, `musiccast_network`, per-module IP list, etc.) that a single
network speaker would not.

### Endpoints CastBridge implements

`system/`: `getDeviceInfo`, `getFeatures`, `getNetworkStatus`,
`getLocationInfo`, `getFuncStatus`, `getNameText`

`main/`: `getStatus`, `setPower`, `setVolume`, `setMute`, `setInput`,
`setSleep`, `setLinkControl`, `setLinkAudioDelay`, `getSoundProgramList`

`netusb/`: `getPlayInfo`, `getPresetInfo`

`dist/`: `getDistributionInfo`, `setClientInfo`, `setServerInfo`,
`startDistribution`, `stopDistribution`, `setDistributionInfo`, `setGroupName`

### Endpoints observed but not implemented

Anything a controller calls that we do not implement is logged at WARNING and
counted in `/status` under `unimplemented_endpoints`. Record findings here:

| Endpoint | Called by | Notes |
|---|---|---|
| _(none yet)_ | | |

## Event channel

**[spec]** Controllers advertise a UDP port via the `X-AppPort` header. The
device pushes JSON state deltas to that IP/port; the subscription lasts about
ten minutes and is refreshed by any subsequent request from the same host.

**[assumed]** Payloads are deltas, scoped by zone, and carry `device_id`:

```json
{"device_id": "00A0DEADBEEF", "main": {"volume": 25}}
```

**[assumed]** Distribution changes are signalled with:

```json
{"device_id": "00A0DEADBEEF", "dist": {"dist_info_updated": true}}
```

after which the controller re-reads `getDistributionInfo`.

## Distribution (MusicCast Link) — the big unknown

**[spec]** A master forms a group by calling distribution endpoints on each
client. The client reports its role via `getDistributionInfo`.

**[observed]** (RX-V6A, fw 1.77 — 2026-08-01) The full grouping sequence,
driven over YXC **without the phone app** (controller = a script), that makes
the master enter `role: server` with our device as a client:

1. `POST dist/setServerInfo` on the **master** —
   `{"group_id": <32-hex>, "zone": ["main"], "type": "add", "client_list": ["<client-ip>"]}`
   → the master adds the client and (fw 1.77, with CastBridge answering) **fetches
   `GET /YamahaExtendedControl/v1/system/getFeatures` from the client on port 80**.
   **[observed, corrected 2026-12-16]** That fetch is **not required**. On an
   RX-V6A at fw 1.80, a capture host with **no** HTTP server on port 80 (and TCP 80
   closed by its firewall) was accepted. The master returned `response_code 0`,
   listed the client in `getDistributionInfo` (`data_type: "base"`), sent the hello
   and streamed audio. The scripts no longer assume a YXC responder on the client.
2. `POST dist/setClientInfo` on the **client** —
   `{"group_id": <same>, "zone": ["main"], "server_ip_address": "<master-ip>"}`.
   Note the parameter is **`server_ip_address`**, not `server_ip` — CastBridge
   currently logs it under `unrecognised_params`. This call only informs a real
   client device or an emulator. A capture-only host can skip it (the master never
   checks it), so the scripts no longer send it.
3. `GET dist/startDistribution?num=1` on the **master** — **must be a GET with a
   `num` query parameter.** A POST with a JSON body (`{"num": 1}`) returns
   `response_code 4` (invalid parameter); this was the single blocker to forming
   a group programmatically. On success the master transitions to `role: server`.
   Teardown is `GET dist/stopDistribution?num=<n>` + `setServerInfo type=remove`,
   **then `POST dist/setServerInfo {"group_id": ""}`** [observed 2026-12-16, fw
   1.80]. Without that last call the master stays `role: server, status: working`
   with an empty client list. The empty `group_id` dissolves the group and returns
   it to `role: none` with `group_id` all zeros, keeping the group name.

**[observed]** The master **does not call `setDistributionInfo` on the client** —
it never negotiates an audio port. Instead it streams the Link session to a
**fixed UDP port `51300`** on the client (from the master's own ephemeral source
port). The first datagram is a 34-byte control "hello":

```
00 02 00 40 | 4c 22 f3 c4 c9 99 | 00 00 | 00 03 01 00 | 00 00 00 00 |
00 0c | c0 a8 0f 18 | 00 00 00 01 | 00 00 00 00
  │        │ master MAC              len=12 ┘ │ master IP (192.0.2.10)  seq=1 ┘
  │ type/flags 00 02 / 00 40
```

**[observed] — SOLVED (2026-08-01).** The client must **answer** the hello, and
the answer is the same 34-byte packet with **opcode `00 04`** (the hello is
`00 02`) and the client's own MAC (bytes 4–9) and IP (bytes 22–25) substituted
in. Sent back to the master (the hello's source), this completes the handshake
and the master **immediately begins streaming audio**. A single reply keeps the
stream alive indefinitely — no per-packet ACK or keepalive is required. Opcodes
`00 03`, echo, and flag-only variants do **not** work; `00 04` is the key.
(Reverse-engineered locally by trying reply variants and watching the master's
reaction — this appears to be undocumented publicly.)

Once answered, the master streams on a second UDP port (observed **51301**) with
a Yamaha framing whose magic is ASCII **`MCST`** ("MusicCast"), and a
timing/heartbeat channel on a third port (observed **51306**, 40-byte packets
with an incrementing counter). The MCST header:

```
4d 43 53 54 | LL LL | 01 00 | TT TT | SS SS | .. .. | .. .. | <master MAC> | ...
  "MCST"       length         type    seq
                              0001=session/control, 0002=audio data
```

`length` (big-endian) is the whole packet length. **[observed, corrected
2026-12-16]** The MCST header is **120 bytes (`0x78`)**, not 136. The 16 bytes at
`0x78` are the per-session key seed, and the encrypted payload follows:

```
0x00  MCST header (120 bytes: magic, length, type, seq, MACs, timing)
0x78  seed[16]   per session, constant across a capture, sent in the clear
0x88  IV[16]     fresh random per packet
0x98  AES-128-CBC ciphertext of one PKCS#7-padded WavPack block
```

See [Link audio encryption](#link-audio-encryption--solved-2026-12-16).

**Audio characteristics** (RX-V6A, HDMI1 input): each audio packet is sent
**twice** (2× redundancy — dedupe on identical consecutive packets). Data-packet
sizes vary in 16-byte steps (792–1016 B). After de-duplication the information
rate is **~230 kbit/s**, stereo, **compressed** — the payload is high-entropy
(≈8 bits/byte) with near-zero sample-to-sample correlation, so it is **not raw
PCM**. It is not cleanly AC-3, AAC, DTS, MP2, or FLAC either (ffmpeg's parsers
resync on coincidental words but fail to decode).

**The payload is encrypted, not a plain codec** [observed 2026-08-02, RX-V6A
fw 1.77, HDMI1]. The decisive test: play a pure **1 kHz sine** — the most
compressible, most repetitive signal there is — into HDMI1 and distribute it.
A plain codec turns a stationary tone into *repeating* frames; encryption makes
every packet unique. Result over two capture sessions (466 and 118 packets):

- `unique_ratio = 1.00` — every de-duped packet distinct (no repeating frames),
- `entropy ≈ 7.998 / 8.0` — payload is indistinguishable from random,
- `autocorr ≈ 0` — no sample-to-sample structure,
- **cross-session overlap = 0%** — the *same* tone played twice yields entirely
  different ciphertext, so the keystream is **per-session** (nonce/IV/counter),
  not a fixed keystream that could be reproduced and XORed away.

So codec identification is blocked on decryption. The per-session keystream means
the key (or key-agreement) lives in the device. *(Superseded 2026-12-16: the
scheme was recovered from older, decryptable firmware, with no hardware needed. See
[Link audio encryption](#link-audio-encryption--solved-2026-12-16). The
"per-session" behaviour is a random seed per session plus a random IV per
packet.)* Scripted end-to-end in
[`scripts/codec_test.py`](../scripts/codec_test.py) (`--external-source` lets the
tone come from any HDMI device, e.g. a Shield in VLC).

**Not HDCP — the Link layer encrypts uniformly** [observed 2026-08-02]. The
RX-V6A reports `server_zone_list: [main, zone2]`, so the stream can be sourced
from either zone. Distributing from **zone2** (which mirrors main via `main_sync`)
gave the identical encrypted fingerprint. To remove HDMI/HDCP from the path
entirely, zone2 was then switched to the **FM tuner** (a non-HDMI source; no
antenna, so noise-floor audio) and distributed: the payload was again max-entropy
(7.997/8.0), byte histogram flat to within noise (top byte value 0.0048 vs the
0.0039 ideal), and — decisively — **structureless**: the most common 2-byte
sequence occurred 6× and the most common 4-byte sequence occurred exactly **once**
across 58 kB, i.e. no recurring codec frame-sync at all. A plain framed codec
would repeat a sync word once per frame (hundreds of times). Since the MCST
framing is identical across main/zone2/tuner, the encryption is applied by the
Link protocol layer regardless of source; HDCP is not the trigger. (Caveat: the
antenna-less tuner emits noise rather than pure silence, so the FM run alone is
*strongly consistent with* — not independent proof of — encryption; the airtight
stationary-signal proof is the HDMI sine above, and the identical framing carries
it to the non-HDMI path.)

**Reproduce:** the handshake + capture is scripted in
[`scripts/link_probe.py`](../scripts/link_probe.py) and
[`scripts/codec_test.py`](../scripts/codec_test.py). Both drive a real receiver
(mutating its group state, restored on exit) and send the `0x0004` reply that
opens the audio stream — see those files' headers. Raw captures of program
material are not committed; only the self-generated 1 kHz reference vector is.

### Link audio encryption — solved (2026-12-16)

**Source.** Firmware for the 2016–2017 MusicCast receivers uses an older update
format that decrypts with published per-model AES keys (unixtract, `keys.ukf`
collection `YAMAHA_AV`): `R0407-0286.bin` (RX-V681/RX-V781/RX-A760/RX-A860
Ver.2.86) and `R0432-0287.bin` (RX-V683/RX-A770/RX-A870 Ver.2.87). Inside, the
network module is ARM Linux 3.2. The MusicCast/Link application is the stripped
binary `/app/vx79` in the cpio root filesystem, with source paths left in its
strings (`dist/datmgr/mcast_crypto.c`, `dist/datmgr/dist_datmgr_wavpack_enc.c`, …).
`scripts/yamaha_fw_unpack.py` unpacks these files. Newer `MID:…/DGT:YES` packages
(RX-A880 family Ver.2.17, MusicCast BAR 40 Ver.5.11) use a different format with
no public keys. The RX-V500A's StreamUnlimited module has no Link code at all.

**Sender pipeline** (`dist_datmgr_tx_task.c`): audio FIFO → **WavPack** encode
(`Lossless` or `Lossy`/hybrid, chosen by link quality; 1,024 frames per block) →
`mcast_crypto` encrypt (max 1,400 bytes) → MCST packet → UDP. The receive side
keeps a retransmit table (`dist_datmgr_rx_retrans.c`).

**Encryption** (`mcast_crypto.c`, addresses from RX-V681 fw 2.86):

- **Session setup** (`0xc5698`): read a 16-byte `seed` from `/dev/urandom` and
  derive the 16-byte key `K = link_key(seed)`.
- **Per packet** (`0xc56cc`): PKCS#7-pad the WavPack block, read a fresh 16-byte
  IV from `/dev/urandom`, AES-128-CBC encrypt in place, then prepend `seed ‖ IV`.
- **`link_key(seed)`** (`0xc5598`): `T = mac(seed, SECRET)`;
  `V = mac(seed, SECRET, T)`; `K = V[16:32]`. This is an HMAC-DRBG-style chain.
- **`mac(k, …)`** (`0xc546c`): a nonstandard HMAC-SHA256. The 16-byte key is
  zero-padded to **32** bytes (not the 64-byte block), and the raw key is hashed
  again after the inner pad:
  `SHA256((k‖0¹⁶ ⊕ 0x5c) ‖ SHA256((k‖0¹⁶ ⊕ 0x36) ‖ k ‖ data…))`.
- **`SECRET`** is a hard-coded 128-byte ASCII string in `vx79` (RX-V681 fw 2.86
  vaddr `0x297850`). It is **identical** in the 2016 and 2017 firmware, and it
  decrypts RX-V6A fw 1.77 (2020) traffic, so the scheme was unchanged across at
  least those generations. It is **not committed** here. The scripts find it in
  a `vx79` you supply by its SHA-256 (`mc_crypto.LINK_SECRET_SHA256`).
- AES is statically linked (its S-box is in `vx79`). `vx79` imports no ciphers
  from OpenSSL, which is why nothing cipher-related shows in its dynamic symbols.

**Header fields, flags and fragments** (`bfb94`/`bf200`; checked on both captures):

| Offset | Field |
|---|---|
| `0x04` u16 | total packet length |
| `0x0C` u32 | flags: `0x01000000` encrypted, `0x40000000` first fragment, `0x80000000` last fragment (captures show `0xC1…`: a whole block, encrypted) |
| `0x38` u16 | payload length (bytes after the 120-byte header) |
| `0x3C` u16 | samples in the block (1024) |
| `0x3E` u8 | data type: `1` raw PCM, `2` WavPack, `3` / `131` non-audio |

- **Fragments.** A block bigger than one datagram (1,400-byte limit) is sent as
  several fragments. Each is encrypted separately (same seed, own IV and padding).
  The receiver decrypts each one and joins the plaintexts from first-fragment to
  last-fragment. Neither capture contained split blocks, so this comes from the
  code; `link_decrypt.py` is tested on synthetic fragments built from real blocks.
- **Plain packets.** Only audio (types 1 and 2) is encrypted. Type `131` (track
  metadata, sequence `0xFFFF`) and type `3` (non-audio) are sent with the
  encrypted flag clear, and the receiver uses the payload as plaintext when it is
  clear. The sender has no setting to skip encryption for audio. If encryption
  fails it sends the plaintext but still sets the flag, so receivers drop it.
- **PCM vs WavPack.** YXC `link_audio_quality` (`compressed` / `uncompressed`)
  chooses WavPack or raw 16-bit stereo PCM. Both are encrypted.

**Consequence:** the seed travels in the clear in every packet and the secret is
a constant shared by every device. Any host that can see the UDP stream can
decrypt it passively; no handshake or per-device key is involved.

**Verification:** `scripts/link_decrypt.py` on the reference vector gives 840/840
packets with valid PKCS#7 padding from a single seed. Every plaintext starts with
the WavPack magic `wvpk`, and `wvunpack` decodes all 840 blocks (48 kHz, 16-bit
stereo, hybrid lossy) without error. A wrong key would pass the padding check on
about 1 packet in 256.

**The reference vector is silence.** All 860,160 decoded frames are zero, and 839
of 840 blocks are the same 70-byte WavPack frame. The 1 kHz tone was not reaching
Link during that capture, so the vector proves the decryption but not the codec
path for real audio. Earlier tone captures (792–1016-byte packets at ~230 kbit/s)
match the size expected for a non-silent WavPack stream. A fresh capture with
audio actually playing is the next check.

**Also in `vx79`, not yet analysed:** MCTREE, the group/network-tree control
protocol (UDP 51200; `mctree_crypto.c`, `mctreeCryptoCreateKey`,
`MUSICCASTMACKEY`, `MUSICCASTAP`), stereo-pair handling (`stpair/`), and the
retransmit-request protocol.

### Prior art (checked 2026-08-01)

The **control** side (YXC) is thoroughly public: Yamaha's own API PDFs,
`aiomusiccast` (Home Assistant), the openHAB `yamahamusiccast` bindings, and
`neutmute/swimbait` (a MusicCast *speaker* emulator, the closest analog to
CastBridge). The **audio stream** side appears unsolved publicly: swimbait
explicitly lists "respond to and receive requests to stream audio" as an
unfinished TODO, and no packet-level writeup, Wireshark dissector, or capture
project for the MusicCast Link audio stream was found. The Wi-Fi audio module is
most likely BridgeCo / Microchip **JukeBlox** (which provides AirPlay + DLNA and
a proprietary multiroom layer) — a possible lead for the stream format, since
other JukeBlox-based products exist. Net: the handshake/format findings below
are at or ahead of the public state of the art; there is no existing
implementation to copy.

### Audio stream parameters — solved (transport, encryption, codec)

The negotiation and transport are understood: `dist/setServerInfo` +
`dist/setClientInfo` + `GET dist/startDistribution?num=` form the group, and the
master then opens the audio path over UDP — hello/reply control on **51300**,
**MCST-framed audio on 51301** (sent 2× for redundancy), timing on **51306** (see
the handshake and framing sections above). The payload is a compressed **stereo
stream at ~230 kbit/s**: one WavPack block per packet, AES-128-CBC encrypted under
a key derived from a per-session seed carried in each packet (see
[Link audio encryption](#link-audio-encryption--solved-2026-12-16)).

### How to reproduce a capture

All the tools drive a **real receiver** directly over YXC — no phone app and no
emulator — and restore its distribution state on exit (your hardware only):

1. `scripts/probe_ssdp.py` — confirm the receiver is discoverable.
2. Put a known signal on a Link-distributing input. Only **HDMI/analog** inputs
   distribute; network/DLNA sources do not. `scripts/codec_test.py` generates a
   1 kHz sine you can play in from any HDMI source (e.g. a Shield in VLC).
3. `scripts/link_probe.py` — form the group, answer the `0x0004` hello, and
   record the MCST audio. `scripts/codec_test.py` does the same and adds the
   plain-vs-encrypted analysis; `--server-zone zone2` sources from Zone 2.
4. `scripts/capture_reference.py` — save a known-plaintext (1 kHz sine)
   ciphertext vector under [`reference/link-audio-1khz/`](../reference/link-audio-1khz/)
   for future decryption validation.
5. Optional: `sudo ./scripts/capture.sh -i <iface> -r <receiver-ip>` records a
   raw pcap alongside.
6. Decrypt: `scripts/yamaha_fw_unpack.py --keys keys.ukf R0407-0286.bin -o fw/R0407`
   (once; about 1.5 min, pure-Python AES), then
   `scripts/link_decrypt.py --vx79 fw/R0407/part2_2/app/vx79 <capture.jsonl|.pcap> -o out.wv`
   and `wvunpack out.wv` (or `ffmpeg -i out.wv out.wav`).

**Network conditions:** capture only works on the same L2 subnet as the receiver,
with no Wi-Fi client isolation and no multicast/IGMP-snooping filtering; wired is
most reliable.

**Do not commit raw captures of copyrighted program material.** The committed
reference vector uses a self-generated tone only.
