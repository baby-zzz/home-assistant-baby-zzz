"""The narrowing of the camera's offer to H.264."""

from custom_components.baby_zzz.sdp import first_mid, prefer_h264
from tests.scripted_camera import OFFER


def test_only_h264_and_its_retransmission_remain():
    result = prefer_h264(OFFER)
    assert "m=video 9 UDP/TLS/RTP/SAVPF 102 103\r\n" in result
    assert "VP8" not in result
    assert "a=rtcp-fb:96" not in result
    assert "a=fmtp:103 apt=102" in result
    # Audio and the data channel are untouched.
    assert "a=rtpmap:111 opus/48000/2" in result
    assert "m=application 9 UDP/DTLS/SCTP webrtc-datachannel" in result
    assert result.endswith("\r\n")


def test_offer_without_h264_is_unchanged():
    offer = OFFER.replace("H264", "VP9")
    assert prefer_h264(offer) == offer


def test_no_media_and_first_mid():
    assert prefer_h264("v=0\r\n") == "v=0\r\n"
    assert first_mid(OFFER) == "0"
    assert first_mid("v=0") == "0"
