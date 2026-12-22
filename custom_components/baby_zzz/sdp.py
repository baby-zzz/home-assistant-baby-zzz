"""SDP helpers. SDP carries IP addresses: never log it."""

from __future__ import annotations


def prefer_h264(sdp: str) -> str:
    """Offer only H.264 (and its retransmission) for video, when the camera can.

    Home Assistant's HLS streams, which Google displays use, need H.264. Answering
    this narrowed offer is a valid answer to the camera's offer. A camera without
    H.264 keeps its own codecs.
    """
    lines = sdp.split("\r\n")
    starts = [i for i, line in enumerate(lines) if line.startswith("m=")]
    if not starts:
        return sdp
    out = lines[: starts[0]]
    for start, end in zip(starts, [*starts[1:], len(lines)], strict=True):
        out.extend(_narrow(lines[start:end]))
    # The trailing CRLF belongs to the description, not to the last section.
    if sdp.endswith("\r\n") and out[-1] != "":
        out.append("")
    return "\r\n".join(out)


def _narrow(section: list[str]) -> list[str]:
    parts = section[0].split(" ")
    if not parts[0].startswith("m=video"):
        return section
    codecs: dict[str, str] = {}
    apt: dict[str, str] = {}
    for line in section:
        if line.startswith("a=rtpmap:"):
            payload, _, codec = line[len("a=rtpmap:") :].partition(" ")
            codecs[payload] = codec.partition("/")[0].upper()
        elif line.startswith("a=fmtp:") and "apt=" in line:
            payload, _, params = line[len("a=fmtp:") :].partition(" ")
            apt[payload] = params.partition("apt=")[2].partition(";")[0]
    h264 = {payload for payload, codec in codecs.items() if codec == "H264"}
    if not h264:
        return section
    keep = h264 | {rtx for rtx, main in apt.items() if main in h264}
    out = [" ".join(parts[:3] + [p for p in parts[3:] if p in keep])]
    for line in section[1:]:
        for prefix in ("a=rtpmap:", "a=fmtp:", "a=rtcp-fb:"):
            if line.startswith(prefix):
                payload = line[len(prefix) :].split(" ", 1)[0]
                if payload != "*" and payload not in keep:
                    break
        else:
            out.append(line)
    return out


def first_mid(sdp: str) -> str:
    """Return the mid of the first media section (the BUNDLE transport)."""
    for line in sdp.splitlines():
        if line.startswith("a=mid:"):
            return line[len("a=mid:") :].strip()
    return "0"
