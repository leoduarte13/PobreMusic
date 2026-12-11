#!/usr/bin/env python3
"""Resolve YouTube Music audio URLs for POBREMUSIC videoIds.

Runs inside a GitHub Action (Azure runner IP) because the YouTube
InnerTube player API blocks the Cloudflare Workers egress IPs with
LOGIN_REQUIRED during waves, while the same iOS client request from a
non-Cloudflare IP succeeds (measured 19/20 from a test VM vs 13/20
from the Worker, same ids, same hour, 2026-12-10).

Output: audio-map.json { videoId: {url, itag, format, expiresAt} }
plus a summary. URLs expire ~6h after generation; the Action runs
every 4h so the map stays fresh. The app plays the URL straight from
the browser (googlevideo URLs are NOT bound to the resolving IP:
measured 206 fetching a Cloudflare-resolved URL from another IP) and
falls back to the Worker /stream when the map has no fresh URL.

Usage:
  python3 resolve.py --ids video-ids.json --out audio-map.json
  python3 resolve.py --ids video-ids.json --sample 20 --out test-result.json
"""
import argparse, concurrent.futures, json, random, sys, time, urllib.request, urllib.error

API_KEY = "AIzaSyAO_FJ2SlqU8Q4STEHLGCilw_Y9_11qcW8"
IOS_UA = "com.google.ios.youtube/20.10.38 (iPhone16,2; U; CPU iOS 18_3_2 like Mac OS X;)"

def ios_player(video_id, timeout=15):
    body = json.dumps({
        "context": {"client": {
            "clientName": "IOS", "clientVersion": "20.10.38",
            "userAgent": IOS_UA, "hl": "en", "gl": "US",
            "deviceMake": "Apple", "deviceModel": "iPhone16,2",
            "osName": "iPhone", "osVersion": "18.3.2.22D82"}},
        "videoId": video_id,
        "playbackContext": {"contentPlaybackContext": {
            "vis": 0, "splay": False, "autoplay": True}},
        "racyCheckOk": True, "contentCheckOk": True}).encode()
    req = urllib.request.Request(
        "https://www.youtube.com/youtubei/v1/player?key=" + API_KEY,
        data=body, method="POST", headers={
            "Content-Type": "application/json", "User-Agent": IOS_UA,
            "Origin": "https://www.youtube.com",
            "X-Goog-Api-Key": API_KEY,
            "X-YouTube-Client-Name": "5",
            "X-YouTube-Client-Version": "20.10.38"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)

def pick_audio(j):
    fmts = [f for f in (j.get("streamingData") or {}).get("adaptiveFormats", [])
            if (f.get("mimeType") or "").startswith("audio/") and f.get("url")]
    if not fmts:
        return None
    mp4 = sorted([f for f in fmts if "audio/mp4" in f["mimeType"]],
                 key=lambda f: f.get("bitrate") or 0, reverse=True)
    fast = next((f for f in mp4 if int(f.get("itag") or 0) == 140), None)
    best = fast or (mp4[0] if mp4 else sorted(
        fmts, key=lambda f: f.get("bitrate") or 0, reverse=True)[0])
    exp = (j.get("streamingData") or {}).get("expiresInSeconds")
    return {
        "url": best["url"],
        "itag": best.get("itag"),
        "format": "aac-" + str(best.get("itag")) if "audio/mp4" in best["mimeType"] else "opus-" + str(best.get("itag")),
        # Safety margin: treat the URL as fresh for 4h (Google says ~6h).
        "expiresAt": int(time.time() * 1000) + 4 * 60 * 60 * 1000,
        "durationSeconds": int((j.get("videoDetails") or {}).get("lengthSeconds") or 0),
    }

def resolve_one(video_id, attempts=2):
    last_status = ""
    for attempt in range(attempts):
        if attempt:
            time.sleep(2)
        try:
            j = ios_player(video_id)
        except Exception as e:  # noqa: BLE001 - record and retry
            last_status = "ERR:" + type(e).__name__
            continue
        last_status = (j.get("playabilityStatus") or {}).get("status", "?")
        if last_status == "OK":
            audio = pick_audio(j)
            if audio:
                return video_id, audio, last_status
    return video_id, None, last_status

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ids", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--sample", type=int, default=0)
    ap.add_argument("--workers", type=int, default=10)
    args = ap.parse_args()
    ids = json.load(open(args.ids))
    if args.sample:
        random.seed(42)
        ids = random.sample(sorted(set(ids)), args.sample)
    t0 = time.time()
    out, statuses = {}, {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as ex:
        for vid, audio, status in ex.map(resolve_one, ids):
            statuses[vid] = status
            if audio:
                out[vid] = audio
    ok = len(out)
    summary = {"ok": ok, "total": len(ids), "rate": round(ok / max(1, len(ids)), 3),
               "seconds": round(time.time() - t0, 1),
               "generatedAt": int(time.time() * 1000),
               "statuses": statuses}
    if args.sample:
        json.dump(summary, open(args.out, "w"), indent=1)
    else:
        json.dump({"generatedAt": summary["generatedAt"], "count": ok,
                   "total": len(ids), "tracks": out},
                  open(args.out, "w"))
        json.dump(summary, open("resolve-summary.json", "w"), indent=1)
    print(f"{ok}/{len(ids)} OK in {time.time() - t0:.0f}s -> {args.out}")

if __name__ == "__main__":
    main()
