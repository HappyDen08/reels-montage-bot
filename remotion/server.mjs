import { createReadStream } from 'node:fs';
import { stat } from 'node:fs/promises';
import http from 'node:http';
import path from 'node:path';
import { renderMedia, selectComposition } from '@remotion/renderer';

const PORT = 3000;
const JOBS = '/data/jobs';
const OUTPUT = '/data/output';
const MAX_BODY = 1_000_000;
// the browser that draws the frames reads the job's photos, clips and sound from this server
const MEDIA = `http://127.0.0.1:${PORT}/media`;
const TYPES = {
  '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.png': 'image/png', '.webp': 'image/webp',
  '.mp4': 'video/mp4', '.m4v': 'video/mp4', '.mov': 'video/quicktime', '.webm': 'video/webm',
};

// the composition, bundled when the image is built
const BUNDLE = path.resolve('build');

const inside = (root, relative) => {
  const resolved = path.resolve(root, relative);
  return resolved.startsWith(root + path.sep) ? resolved : null;
};

const send = (res, status, body) => {
  res.writeHead(status, { 'content-type': 'application/json' });
  res.end(JSON.stringify(body));
};

async function media(req, res) {
  const file = inside(JOBS, decodeURIComponent(new URL(req.url, MEDIA).pathname.slice('/media/'.length)));
  const type = file && TYPES[path.extname(file).toLowerCase()];
  const info = type && (await stat(file).catch(() => null));
  if (!info?.isFile()) return send(res, 404, { detail: 'not found' });
  // the page that draws the frames is served from another port, and fetches clips with fetch()
  res.writeHead(200, { 'content-type': type, 'content-length': info.size, 'access-control-allow-origin': '*' });
  createReadStream(file).pipe(res);
}

async function render(req, res) {
  let raw = '';
  for await (const chunk of req) {
    raw += chunk;
    if (raw.length > MAX_BODY) return send(res, 413, { detail: 'request is too large' });
  }
  const { props, output } = JSON.parse(raw);
  const target = typeof output === 'string' && inside(OUTPUT, output);
  if (!target || !target.endsWith('.mp4')) return send(res, 422, { detail: 'output must be an .mp4 file in /data/output' });
  const id = props.code ? 'Animation' : 'Reel';
  if (props.code) {
    try {
      // only parses the model's code, wrapped as in Animation.tsx; it runs in the browser alone
      new Function(`"use strict"; {${props.code}\n}`);
    } catch (error) {
      return send(res, 422, { detail: `the code does not parse: ${error.message}` });
    }
  }
  const inputProps = { ...props, media: MEDIA };
  const composition = await selectComposition({ serveUrl: BUNDLE, id, inputProps });
  // one tab: with clips decoded in the page, two tabs and the encoder ran out of the memory Docker gives it
  await renderMedia({ composition, serveUrl: BUNDLE, codec: 'h264', audioCodec: 'aac', outputLocation: target, inputProps, concurrency: 1, jpegQuality: 95 });
  send(res, 200, { frames: composition.durationInFrames });
}

http.createServer((req, res) => {
  const route = req.method === 'GET' && req.url.startsWith('/media/') ? media
    // only the renderer orders videos: a request with an origin comes from the page, where the model's code runs
    : req.method === 'POST' && req.url === '/render' && !req.headers.origin ? render : null;
  if (!route) return send(res, 404, { detail: 'not found' });
  route(req, res).catch((error) => {
    console.error(error);
    if (!res.headersSent) send(res, 500, { detail: String(error?.message ?? error).slice(0, 1000) });
  });
}).listen(PORT);
