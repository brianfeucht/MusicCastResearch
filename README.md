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
- **The audio payload is encrypted**, not merely an unknown codec. A pure 1 kHz
  sine — the most compressible signal there is — comes out max-entropy, all-unique,
  and structureless, with **0 % cross-session overlap**, i.e. a *per-session
  keystream*. This holds for both the `main` and `zone2` server zones and for a
  non-HDMI (FM tuner) source, so it is **Link-layer encryption, not HDCP**.
- **Consequence:** identifying the codec is blocked on decryption. The key lives
  in the device and the firmware is encrypted, so recovery points at hardware
  flash extraction rather than any network-side attack.

Full write-up: **[`docs/protocol-notes.md`](docs/protocol-notes.md)**.

## Layout

| Path | What |
|---|---|
| [`docs/protocol-notes.md`](docs/protocol-notes.md) | The core research: discovery, YXC control, the Link handshake, MCST framing, the encryption finding, prior art. |
| [`reference/rx-v6a/`](reference/rx-v6a/) | Ground-truth YXC responses captured from a real RX-V6A (fw 1.77). |
| [`reference/link-audio-1khz/`](reference/link-audio-1khz/) | Known-plaintext (1 kHz sine) **ciphertext vector** — decrypt these bytes to validate any recovered key. |
| `scripts/probe_ssdp.py` | SSDP/UPnP discovery probe. |
| `scripts/link_probe.py` | Drive a real receiver into a Link group, answer the `0x0004` hello, capture the MCST audio. |
| `scripts/codec_test.py` | The above plus plain-vs-encrypted analysis of the captured stream. |
| `scripts/capture_reference.py` | Save a known-plaintext ciphertext vector for future decryption validation. |
| `scripts/capture.sh` | `tcpdump` wrapper to record a raw pcap alongside a probe. |

## Using the scripts

Pure-Python **stdlib only** — no install step. Each script drives a **real
receiver** over YXC and restores its state on exit (your own hardware only):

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
```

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
