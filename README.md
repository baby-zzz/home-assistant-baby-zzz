# Baby Zzz's for Home Assistant

A Home Assistant integration for [Baby Zzz's](https://babyzzz.app), a baby monitor app.
It puts your Baby Zzz's cameras into Home Assistant, so you can watch them on a
dashboard, use them in automations and expose them to a voice assistant.

**This is an early version.** Sign-in works only after the Baby Zzz's service has
turned on Home Assistant. If the sign-in page shows an error, it is not on yet.

Baby Zzz's is not a medical device. Neither the app nor this integration replaces
checking on your child. Do not rely on either of them to keep a child safe.

## What it does

- Adds one device for each camera of your account.
- **Camera**: live picture and sound, over WebRTC and HLS, and a still image.
- **Last picture** sensor: when the still image was saved.
- **Online** sensor, for IP cameras connected through Baby Zzz's Desktop.
- **Alerts snoozed** switch: snoozes your noise alerts for one camera for 30 minutes.

## What it does not do

- **No alert entities.** Noise and cry alerts reach only the phone apps, as push
  notifications.
- **No online status for phone cameras.** Home Assistant only learns that a phone
  camera is off when you try to watch it.
- No noise level, sleep sounds, talk-back, screen light or camera movement.
- It cannot create, rename or remove cameras. Its sign-in cannot reach your account
  settings, family members or purchases.
- Watching in Home Assistant does not silence the alerts on your phones.

## Requirements

- Home Assistant 2026.10 or newer. An Echo Show needs 2026.11 or newer.
- Home Assistant's go2rtc integration, for live video. It is part of the default
  configuration in Home Assistant OS and in the container images. In other
  installations, set it up with the address of your own go2rtc server.
- The [My Home Assistant](https://www.home-assistant.io/integrations/my/) link
  integration, for sign-in. It is part of the default configuration.
- A camera that is running: a phone in camera mode with the Baby Zzz's app open, or
  an IP camera with Baby Zzz's Desktop running.

## Install

<!-- ha-marketplace:exclude-start -->

This repository is not in the catalog. Add it from its link:

1. Go to **Settings**, **Marketplace**. Before Home Assistant 2026.11, open HACS.
2. Choose **Add from link** (in HACS, **Custom repositories** with the type
   **Integration**). Enter `https://github.com/baby-zzz/home-assistant-baby-zzz`.
3. The Marketplace asks you to connect GitHub if you have not.
4. Open **Baby Zzz's**, choose **Install**, then restart Home Assistant if it asks.

[![Open the repository in your Home Assistant.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=baby-zzz&repository=home-assistant-baby-zzz&category=integration)

<!-- ha-marketplace:exclude-end -->

## Set up

1. Go to **Settings**, **Devices & services**, **Add integration**.
2. Choose **Baby Zzz's**.
3. Sign in on the Baby Zzz's page that opens. Home Assistant never sees your password.

If your sign-in ends, Home Assistant asks you to sign in again. Removing the
integration signs it out.

## How live video works

Video starts only when something watches, and stops after nobody has watched for
about 30 seconds (a Home Assistant player can keep it open a little longer).

- **Dashboards** use WebRTC.
- **Displays and players that need HLS** get H.264 video, which is not converted.
  Only the sound is converted to AAC, by ffmpeg.

Things to know:

- The still image is the last picture saved by the app, usually when somebody stopped
  watching. It also shows while the camera is off, so it can be old. The **Last
  picture** sensor says when it was saved. Showing it never starts the camera.
- The first live picture takes a while. In a test on one computer, with a simulated
  camera, HLS was playable after about 11 seconds.
- A camera that cannot send H.264 video may not play on displays that need HLS.
- Leave **Preload stream** off for these cameras. It would keep the camera streaming
  all the time.
- Watching from Home Assistant uses your plan like watching in the app does. This
  includes the free plan's relay hours and, for IP cameras, its relay days.

## Displays (Google and Alexa)

**A display is not enough to watch a child.** It works only while your internet,
Google or Amazon, and Home Assistant all work. Do not use it as your only monitor.

The aim is "Hey Google, show the nursery", or "Alexa, show the nursery".

1. Set up Home Assistant Cloud, or Home Assistant's
   [Google Assistant](https://www.home-assistant.io/integrations/google_assistant/) or
   [Alexa](https://www.home-assistant.io/integrations/alexa.smart_home/) support.
2. Expose the Baby Zzz's camera to the assistant.
3. Name the camera and its room the way you want to say it.

Google displays play HLS. An Echo Show uses WebRTC. The camera offers both.

**No Google or Amazon device has been tested with this integration.** We tested only
what Home Assistant answers to the requests those services send.

Things to know:

- A Google display needs an HTTPS address of your Home Assistant that it can reach.
- With WebRTC, the display must also be able to reach Home Assistant for the video,
  usually on the same network.
- Alexa waits only a few seconds for video. A camera that is slow to start may fail
  the first time.

## Privacy

- Video and sound go from the camera to your Home Assistant. They go directly when
  the network allows it, and otherwise through the Baby Zzz's relay server, as in the
  app.
- From Home Assistant they go wherever you send them. If you expose a camera to
  Google, or use a cloud service for remote access, the picture passes through it.
- The Baby Zzz's [Privacy Policy](https://babyzzz.app/privacy) applies to what Home
  Assistant sends to the Baby Zzz's service.
- The integration records nothing. Home Assistant's own actions, such as camera
  record and snapshot, can save pictures if you use them.
- The sign-in tokens are stored in Home Assistant's configuration. Downloaded
  diagnostics leave them out, along with camera names and identifiers.

## Development

```sh
uv venv --python 3.14 .venv
uv pip install -p .venv/bin/python -r requirements_test.txt playwright
.venv/bin/ruff check .
.venv/bin/pytest
```

The tests use fake services on your own computer. Two scripts check real video, with
Google Chrome as a simulated camera:

```sh
.venv/bin/python scripts/e2e_video.py /path/to/go2rtc   # needs ffmpeg
.venv/bin/python scripts/e2e_home_assistant.py          # needs Docker and ffmpeg
```

To point the integration at another server, add this to `configuration.yaml`:

```yaml
baby_zzz:
  api_url: http://localhost:3000
  issuer: http://localhost:8080/realms/example
  # Only if go2rtc's RTSP port is not the usual one:
  go2rtc_rtsp_url: rtsp://localhost:8554
```

## License

[ISC](LICENSE)
