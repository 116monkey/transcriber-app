#!/usr/bin/env node
// One-shot generator for tray template icons. No deps.
// Forms are placeholders for #1: idle = thin ring outline, recording =
// solid disk. Pure-black silhouette + alpha; setTemplateImage(true) at
// load time will tint per system theme. Final shapes will be replaced
// in a later assets-only commit; logic does not depend on shape.
//
// Run: `node scripts/make-tray-icons.cjs`
// Output: assets/tray/{idle,recording}{,@2x}.png (PNG color type 4,
// 8-bit grayscale + alpha).
'use strict';

const fs = require('node:fs');
const path = require('node:path');
const zlib = require('node:zlib');

const OUT_DIR = path.resolve(__dirname, '..', 'assets', 'tray');

// CRC32 table (Node 22+ has zlib.crc32; we target Node >=20, so own it).
const CRC_TABLE = (() => {
  const t = new Uint32Array(256);
  for (let i = 0; i < 256; i++) {
    let c = i;
    for (let k = 0; k < 8; k++) {
      c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    }
    t[i] = c >>> 0;
  }
  return t;
})();

function crc32(buf) {
  let c = 0xffffffff;
  for (let i = 0; i < buf.length; i++) {
    c = CRC_TABLE[(c ^ buf[i]) & 0xff] ^ (c >>> 8);
  }
  return (c ^ 0xffffffff) >>> 0;
}

function chunk(type, data) {
  const typeBuf = Buffer.from(type, 'ascii');
  const len = Buffer.alloc(4);
  len.writeUInt32BE(data.length, 0);
  const crc = Buffer.alloc(4);
  crc.writeUInt32BE(crc32(Buffer.concat([typeBuf, data])), 0);
  return Buffer.concat([len, typeBuf, data, crc]);
}

// Geometry: rOut = W/3, stroke = W/9, rIn = rOut - stroke = 2W/9.
//   W=18 -> diameter 12, stroke 2 -> rOut=6, rIn=4.
//   W=36 -> diameter 24, stroke 4 -> rOut=12, rIn=8.
// Binary edges (no antialiasing) - kept dead-simple for a placeholder.
function renderCircle(W, H, shape) {
  const cx = (W - 1) / 2;
  const cy = (H - 1) / 2;
  const rOut = W / 3;
  const rIn = (2 * W) / 9;
  const rOut2 = rOut * rOut;
  const rIn2 = rIn * rIn;

  const rowBytes = 1 + W * 2; // filter byte + 2 bytes/pixel (y, a)
  const raw = Buffer.alloc(rowBytes * H);
  for (let y = 0; y < H; y++) {
    const rowStart = y * rowBytes;
    raw[rowStart] = 0; // PNG filter: None
    for (let x = 0; x < W; x++) {
      const dx = x - cx;
      const dy = y - cy;
      const d2 = dx * dx + dy * dy;
      const inside =
        shape === 'recording'
          ? d2 <= rOut2
          : d2 <= rOut2 && d2 >= rIn2;
      const i = rowStart + 1 + x * 2;
      raw[i] = 0; // grayscale: pure black
      raw[i + 1] = inside ? 255 : 0; // alpha
    }
  }
  return raw;
}

function buildPng(W, H, shape) {
  const SIG = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);
  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(W, 0);
  ihdr.writeUInt32BE(H, 4);
  ihdr[8] = 8; // bit depth
  ihdr[9] = 4; // color type: grayscale + alpha
  ihdr[10] = 0; // compression: deflate
  ihdr[11] = 0; // filter method: standard
  ihdr[12] = 0; // interlace: none

  const raw = renderCircle(W, H, shape);
  const idat = zlib.deflateSync(raw);

  return Buffer.concat([
    SIG,
    chunk('IHDR', ihdr),
    chunk('IDAT', idat),
    chunk('IEND', Buffer.alloc(0)),
  ]);
}

function main() {
  fs.mkdirSync(OUT_DIR, { recursive: true });
  const targets = [
    { name: 'idle.png', W: 18, H: 18, shape: 'idle' },
    { name: 'idle@2x.png', W: 36, H: 36, shape: 'idle' },
    { name: 'recording.png', W: 18, H: 18, shape: 'recording' },
    { name: 'recording@2x.png', W: 36, H: 36, shape: 'recording' },
  ];
  for (const t of targets) {
    const out = path.join(OUT_DIR, t.name);
    fs.writeFileSync(out, buildPng(t.W, t.H, t.shape));
    process.stdout.write(`wrote ${out}\n`);
  }
}

main();
