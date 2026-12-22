# Baby Zzz's for Home Assistant

A Home Assistant integration for [Baby Zzz's](https://babyzzz.app), a baby monitor app.
It puts your Baby Zzz's cameras into Home Assistant, so you can watch them on a
dashboard, use them in automations and expose them to a voice assistant.

**This is an early version. You cannot sign in yet.** The Baby Zzz's service does not
accept Home Assistant sign-ins at the moment. This page will say when it does.

Baby Zzz's is not a medical device. Neither the app nor this integration replaces
checking on your child. Do not rely on either of them to keep a child safe.

## What it does

- Adds one device for each camera of your account.
- **Camera**: live picture and sound, and a still image.
- **Online** sensor, for IP cameras connected through Baby Zzz's Desktop.
- **Alerts snoozed** switch: snoozes your noise alerts for one camera for 30 minutes.

## What it does not do

- **No alert entities.** Noise and cry alerts reach only the phone apps, as push
  notifications.
- **No online status for phone cameras.** Home Assistant only learns that a phone
  camera is off when you try to watch it.
- No noise level, sleep sounds, talk-back, screen light or camera movement.
- It cannot create, rename or remove cameras.

## Requirements

- Home Assistant 2026.10 or newer.
- Home Assistant's go2rtc integration, for live video. It is part of the default
  configuration in Home Assistant OS and in the container images. In other
  installations, set it up with the address of your own go2rtc server.
- The [My Home Assistant](https://www.home-assistant.io/integrations/my/) link
  integration, for sign-in. It is part of the default configuration.
- A camera that is running: a phone in camera mode with the Baby Zzz's app open, or
  an IP camera with Baby Zzz's Desktop running.

## Install

This repository is not in the Home Assistant catalog. Add it yourself:

1. Open the Marketplace (called HACS before Home Assistant 2026.11).
2. Add this repository from its link:
   `https://github.com/baby-zzz/home-assistant-baby-zzz`. In HACS, this is
   **Custom repositories**, with the type **Integration**.
3. Install **Baby Zzz's** and restart Home Assistant.

## Set up

1. Go to **Settings**, **Devices & services**, **Add integration**.
2. Choose **Baby Zzz's**.
3. Sign in on the Baby Zzz's page that opens. Home Assistant never sees your password.

Removing the integration signs it out.

## How live video works

Video starts only when something watches, and stops after nobody has watched for
about 30 seconds (a Home Assistant player can keep it open a little longer).

- **Dashboards** use WebRTC.
- **Displays and players that need HLS** get H.264 video, which is not converted.
  Only the sound is converted to AAC, by ffmpeg.

Things to know:

- The first picture takes a while. In a test on one computer, with a simulated
  camera, HLS was playable after about 11 seconds.
- A camera that cannot send H.264 video may not play on displays that need HLS.
- Leave **Preload stream** off for these cameras. It would keep the camera streaming
  all the time.
- Watching from Home Assistant uses your plan like watching in the app does. This
  includes the free plan's relay hours and, for IP cameras, its relay days.

## Google Assistant and Nest Hub

The aim is "Hey Google, show the nursery".

1. Set up Home Assistant's
   [Google Assistant](https://www.home-assistant.io/integrations/google_assistant/)
   support, or Home Assistant Cloud. Your Home Assistant needs an HTTPS address that
   the display can reach.
2. Expose the Baby Zzz's camera to Google Assistant.
3. Name the camera and its room the way you want to say it.

**This has not been tested on a Nest Hub or any other Google device yet.**

## Privacy

- Video and sound go from the camera to your Home Assistant. They go directly when
  the network allows it, and otherwise through the Baby Zzz's relay server, as in the
  app.
- From Home Assistant they go wherever you send them. If you expose a camera to
  Google, or use a cloud service for remote access, the picture passes through it.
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
