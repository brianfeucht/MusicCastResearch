# MusicCast Link — protocol research

Reverse-engineering notes and tooling for **Yamaha's MusicCast Link** audio
distribution protocol: how a Yamaha receiver discovers group members, negotiates
a Link group over the Yamaha Extended Control (YXC) HTTP API, and streams audio
to them.

This is a **research repository** — documentation and standalone capture/analysis
scripts. There is no product or service here; it does not run a device or
republish audio. (It began as an emulator experiment; that code has been removed
and only the protocol findings remain.)

## Key findings

- **The Link grouping handshake is fully worked out.** `dist/setServerInfo` +
  `dist/setClientInfo` + `GET dist/startDistribution?num=` form the group; the
  master then opens a UDP audio path — control/hello on port 51300, **MCST-framed
  audio on 51301** (sent twice for redundancy), timing on 51306. A specific
  `0x0004` reply to the master's hello is what unlocks the stream.
- **Only HDMI/analog inputs distribute** over Link. Network/DLNA sources do not.
- **The audio payload is encrypted at the Link layer**, not by HDCP. A pure 1 kHz
  sine comes out max-entropy and all-unique, with 0 % overlap between sessions,
  from `main`, `zone2` and a non-HDMI (FM tuner) source alike.
- **The encryption is solved (2026-12-16).** Each packet is
  `120-byte MCST header ‖ seed[16] ‖ IV[16] ‖ AES-128-CBC(WavPack block)`. The key
  is derived from the per-session seed, which is **sent in the clear**, using a
  constant secret hard-coded in the network-module firmware. The scheme was
  recovered from older firmware that decrypts with published keys, and verified
  on 840/840 packets of the RX-V6A reference capture.
- **The codec is WavPack** (lossless or hybrid-lossy, picked by link quality;
  48 kHz, 16-bit, 1,024 frames per packet).
- **The committed reference vector turned out to be digital silence.** It proves
  the decryption, but a capture with the tone actually playing is still needed.

Full write-up: **[`docs/protocol-notes.md`](docs/protocol-notes.md)**.

## Layout

| Path | What |
|---|---|
| [`docs/protocol-notes.md`](docs/protocol-notes.md) | The core research: discovery, YXC control, the Link handshake, MCST framing, the encryption finding, prior art. |
| [`reference/rx-v6a/`](reference/rx-v6a/) | Ground-truth YXC responses captured from a real RX-V6A (fw 1.77). |
| [`reference/link-audio-1khz/`](reference/link-audio-1khz/) | Ciphertext vector from an RX-V6A (decrypts to WavPack; the content is silence, see its README). |
| `scripts/probe_ssdp.py` | SSDP/UPnP discovery probe. |
| `scripts/link_probe.py` | Drive a real receiver into a Link group, answer the `0x0004` hello, capture the MCST audio. |
| `scripts/codec_test.py` | The above plus plain-vs-encrypted analysis of the captured stream. |
| `scripts/capture_reference.py` | Save a known-plaintext ciphertext vector for future decryption validation. |
| `scripts/capture.sh` | `tcpdump` wrapper to record a raw pcap alongside a probe. |
| `scripts/yamaha_fw_unpack.py` | Decrypt and unpack old-format `R0xxx` receiver firmware (keys supplied by you, from unixtract). |
| `scripts/link_decrypt.py` | Decrypt captured MCST packets (`.jsonl` or `.pcap`) to a WavPack `.wv` stream. |
| `scripts/mc_crypto.py` | Shared stdlib-only crypto: AES-128, the Link key derivation, secret lookup. |

## Using the scripts

Pure-Python **stdlib only** — no install step. The capture scripts drive a **real
receiver** over YXC and restore its state on exit (your own hardware only). The
decryption scripts work offline:

```bash
# 1. Confirm the receiver is discoverable
./scripts/probe_ssdp.py --yamaha-only

# 2. Capture + analyse the Link audio stream (play the generated 1 kHz tone
#    into an HDMI/analog input first — see the script header)
./scripts/codec_test.py --receiver <ip> --client-ip <this-host-ip> \
    --client-mac <this-host-mac> --external-source --input hdmi1

# 3. Save a known-plaintext ciphertext vector
./scripts/capture_reference.py --receiver <ip> --client-ip <this-host-ip> \
    --client-mac <this-host-mac> --seconds 20

# 4. Decrypt it. First unpack firmware once, to get the Link secret (needs
#    unixtract's keys.ukf and an R0407/R0432 firmware .bin from Yamaha):
./scripts/yamaha_fw_unpack.py --keys keys.ukf R0407-0286.bin -o fw/R0407
./scripts/link_decrypt.py --vx79 fw/R0407/part2_2/app/vx79 \
    reference/link-audio-1khz/ciphertext-mcst.jsonl -o link.wv
wvunpack link.wv          # or: ffmpeg -i link.wv link.wav
```

No Yamaha keys or secrets are stored in this repository: the firmware keys come
from unixtract, and the Link secret is read from firmware you download yourself.

Each file's docstring documents its setup and flags.

## Scope and ethics

- Built against Yamaha's **publicly published** YXC HTTP API and observations of
  traffic on the author's own network. **Not affiliated with or endorsed by
  Yamaha.**
- The scripts mutate a receiver's Link group state; run them only against
  hardware you own.
- **Do not commit raw captures of copyrighted program material.** The only
  committed audio bytes are the self-generated 1 kHz reference tone and its
  ciphertext.

## License

MIT — see [LICENSE](LICENSE).
