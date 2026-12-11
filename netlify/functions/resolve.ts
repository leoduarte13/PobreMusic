// POBREMUSIC resolver — roda no Netlify (AWS Lambda), NÃO na Cloudflare.
// Motivo: o endpoint youtubei/v1/player do YouTube devolve LOGIN_REQUIRED
// para os IPs de saída da Cloudflare durante as ondas de bloqueio, mas o
// MESMO pedido com o MESMO cliente iOS passa de IPs fora da Cloudflare
// (medido 2026-12-10: 19/20 a partir de uma VM, contra 13/20 pelo Worker).
// Esta função resolve videoId -> URL direta de áudio (itag 140 AAC) e o
// Worker da Cloudflare usa essa URL no /stream, mantendo o proxy.
// Sem login, sem Premium, sem abrir o YouTube Music.
import type { Handler } from '@netlify/functions';

const API_KEY = 'AIzaSyAO_FJ2SlqU8Q4STEHLGCilw_Y9_11qcW8';
const IOS_UA =
  'com.google.ios.youtube/20.10.38 (iPhone16,2; U; CPU iOS 18_3_2 like Mac OS X;)';

const CORS = {
  'Content-Type': 'application/json',
  'Access-Control-Allow-Origin': '*',
  'Cache-Control': 'no-store',
};

function json(statusCode: number, body: unknown) {
  return { statusCode, headers: CORS, body: JSON.stringify(body) };
}

async function iosPlayer(videoId: string): Promise<any> {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 4000);
  try {
    const res = await fetch(
      `https://www.youtube.com/youtubei/v1/player?key=${API_KEY}&prettyPrint=false`,
      {
        method: 'POST',
        signal: controller.signal,
        headers: {
          'Content-Type': 'application/json',
          'User-Agent': IOS_UA,
          Origin: 'https://www.youtube.com',
          'X-Goog-Api-Key': API_KEY,
          'X-YouTube-Client-Name': '5',
          'X-YouTube-Client-Version': '20.10.38',
        },
        body: JSON.stringify({
          context: {
            client: {
              clientName: 'IOS',
              clientVersion: '20.10.38',
              userAgent: IOS_UA,
              hl: 'en',
              gl: 'US',
              deviceMake: 'Apple',
              deviceModel: 'iPhone16,2',
              osName: 'iPhone',
              osVersion: '18.3.2.22D82',
            },
          },
          videoId,
          playbackContext: {
            contentPlaybackContext: {
              vis: 0,
              splay: false,
              autoplay: true,
              autonavState: 'STATE_OFF',
              html5Preference: 'HTML5_PREF_WANTS',
            },
          },
          racyCheckOk: true,
          contentCheckOk: true,
        }),
      },
    );
    return await res.json();
  } finally {
    clearTimeout(timeout);
  }
}

function pickAudio(j: any) {
  const fmts = ((j?.streamingData?.adaptiveFormats || []) as any[]).filter(
    (f) => typeof f?.mimeType === 'string' && f.mimeType.startsWith('audio/') && f.url,
  );
  if (!fmts.length) return null;
  const mp4 = fmts
    .filter((f) => f.mimeType.includes('audio/mp4'))
    .sort((a, b) => (b.bitrate || 0) - (a.bitrate || 0));
  const fast =
    mp4.find((f) => Number(f.itag) === 140) ||
    mp4[0] ||
    fmts.sort((a, b) => (b.bitrate || 0) - (a.bitrate || 0))[0];
  return {
    url: fast.url as string,
    mimeType: fast.mimeType as string,
    bitrate: fast.bitrate as number,
    itag: fast.itag as number,
    format: String(fast.mimeType || '').includes('audio/mp4')
      ? 'aac-' + fast.itag
      : 'opus-' + fast.itag,
    durationSeconds: Number(j?.videoDetails?.lengthSeconds || 0),
    title: (j?.videoDetails?.title || '') as string,
    author: (j?.videoDetails?.author || '') as string,
    // Margem de segurança: a URL do Google expira em ~6h.
    expiresAt: Date.now() + 4 * 60 * 60 * 1000,
  };
}

export const handler: Handler = async (event) => {
  if (event.httpMethod === 'OPTIONS') {
    return { statusCode: 204, headers: CORS, body: '' };
  }
  const params = event.queryStringParameters || {};
  const videoId = String(params.v || params.videoId || '').trim();
  if (!/^[A-Za-z0-9_-]{11}$/.test(videoId)) {
    return json(400, { error: 'bad videoId, expected 11 chars' });
  }
  let last: any = null;
  // 2 tentativas rápidas: a onda passa em segundos; o timeout da
  // função no plano gratuito é 10s, então cada tentativa tem 4s.
  for (let attempt = 0; attempt < 2; attempt++) {
    if (attempt) await new Promise((r) => setTimeout(r, 1500));
    try {
      const j = await iosPlayer(videoId);
      last = j;
      if (j?.playabilityStatus?.status === 'OK') {
        const audio = pickAudio(j);
        if (audio) return json(200, { videoId, resolver: 'netlify-ios', ...audio });
      }
    } catch (e: any) {
      last = { error: String(e?.message || e) };
    }
  }
  return json(502, {
    error: 'no playable audio',
    videoId,
    status: last?.playabilityStatus?.status,
    reason: last?.playabilityStatus?.reason,
  });
};
