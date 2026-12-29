# Offcut

Download a video from YouTube, X (Twitter), TikTok or Instagram, trim it, and save it as MP4 or MP3. It runs on your own computer.

## Start it

Double-click `start.bat`. It opens http://localhost:5077 in your browser. Close the black window to stop it.

It needs Python 3.10+ and Node.js 22+ installed. The first run on a new computer installs everything else into this folder.

## Use it from GitHub Pages

https://jawsawn.github.io/offcut/ shows the same page. GitHub Pages can't download videos itself, so Offcut still has to be running on your computer. Start it with `start.bat`, open the page, and it connects by itself. Chrome and Edge may ask once whether the page can reach apps on your device, so choose Allow. Safari doesn't let websites do this, so use http://localhost:5077 there.

If you fork this, change `HOSTED_PAGE` in `app.py` to your own Pages address, and the download link in `static/index.html`. Offcut turns away every other website.

## Put it on your own server (Oracle Cloud Free Tier)

With a server there's nothing to run on your PC, and it works on your phone too. It's private: you need a password to open it.

1. Run `server\make-setup.bat` and choose a password. It writes `server\my-setup.sh`.
2. In Oracle Cloud, create an instance with **Ubuntu 24.04** and an **Always Free** shape. `VM.Standard.A1.Flex` with 2 OCPUs and 12 GB is best. `VM.Standard.E2.1.Micro` works, but Exact cuts are slow.
3. Give it a public IPv4 address, and add `my-setup.sh` as the cloud-init script under the advanced options.
4. In the subnet's security list, allow TCP ports 80 and 443 from `0.0.0.0/0`.
5. After about 5 minutes, open `https://1-2-3-4.sslip.io`, using your server's IP address with dashes. The user name is `offcut`.

YouTube often treats servers as bots, so it may refuse to work there even when it works on your PC.

## If downloads stop working

These sites change often. Run `update.bat`, then start Offcut again.

Sites sometimes take a burst of requests for a bot and turn it away. Offcut sends as few requests as it can, and if a site refuses, it waits and tries again by itself: after 1 minute, then 3, 10 and 30. There's nothing to press. If it's still refused after that, the block usually clears within a few hours.

Offcut doesn't sign in anywhere, so private posts, age-restricted videos and Instagram stories won't download.

## Trimming before you download (YouTube)

**Trim first** opens the editor straight away with a low-quality preview from YouTube. When you save, Offcut downloads only the part you kept, in the quality you picked. If a video doesn't offer a preview, you'll only see **Download**, which fetches the whole video first.

## Trimming

- Drag the yellow marks, type a time, or press `I` and `O` while the video plays.
- With a mark selected, the arrow keys move it 0.1 s (1 s with Shift).
- `Space` plays or pauses. The left and right arrow keys move 1 s (5 s with Shift).
- **Exact** cuts right on your marks by re-encoding. **Quick** copies the video as it is, so it is fast and lossless, but it can start a little early.

Downloaded videos stay in `cache` for a day, and older ones are cleared the next time Offcut starts.

Only download videos you own or have permission to use.
