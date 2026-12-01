import { mkdir, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { deflateSync } from 'node:zlib';

const desktopDirectory = path.dirname(fileURLToPath(import.meta.url));
const outputDirectory = path.join(desktopDirectory, 'assets');
const sizes = [16, 24, 32, 48, 64, 128, 256];
const crcTable = Array.from({ length: 256 }, (_, value) => {
  let current = value;
  for (let bit = 0; bit < 8; bit += 1) current = current & 1 ? 0xedb88320 ^ (current >>> 1) : current >>> 1;
  return current >>> 0;
});

function crc32(buffer) {
  let crc = 0xffffffff;
  for (const byte of buffer) crc = crcTable[(crc ^ byte) & 0xff] ^ (crc >>> 8);
  return (crc ^ 0xffffffff) >>> 0;
}

function chunk(type, data) {
  const name = Buffer.from(type, 'ascii');
  const length = Buffer.alloc(4);
  length.writeUInt32BE(data.length);
  const checksum = Buffer.alloc(4);
  checksum.writeUInt32BE(crc32(Buffer.concat([name, data])));
  return Buffer.concat([length, name, data, checksum]);
}

function inRoundedRectangle(x, y, left, top, width, height, radius) {
  const centerX = Math.max(left + radius, Math.min(x, left + width - radius));
  const centerY = Math.max(top + radius, Math.min(y, top + height - radius));
  return (x - centerX) ** 2 + (y - centerY) ** 2 <= radius ** 2;
}

function png(size) {
  const rows = Buffer.alloc((size * 4 + 1) * size);
  const scale = size / 256;
  for (let y = 0; y < size; y += 1) {
    const rowOffset = y * (size * 4 + 1);
    rows[rowOffset] = 0;
    for (let x = 0; x < size; x += 1) {
      const px = (x + 0.5) / scale;
      const py = (y + 0.5) / scale;
      let color = [14, 26, 31, 0];
      if (inRoundedRectangle(px, py, 8, 8, 240, 240, 52)) {
        color = [14, 26, 31, 255];
        const upperBar = inRoundedRectangle(px, py, 120, 86, 92, 20, 6);
        const lowerBar = inRoundedRectangle(px, py, 120, 150, 112, 18, 6);
        const play = py >= 94 && py <= 162 && px >= 58 + (py - 94) * 0.28 && px <= 106 - (py - 94) * 0.28;
        if (upperBar || play) color = [232, 181, 74, 255];
        else if (lowerBar) color = [90, 200, 180, 255];
      }
      const pixelOffset = rowOffset + 1 + x * 4;
      rows.set(color, pixelOffset);
    }
  }
  const header = Buffer.alloc(13);
  header.writeUInt32BE(size, 0);
  header.writeUInt32BE(size, 4);
  header[8] = 8;
  header[9] = 6;
  return Buffer.concat([
    Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]),
    chunk('IHDR', header),
    chunk('IDAT', deflateSync(rows, { level: 9 })),
    chunk('IEND', Buffer.alloc(0)),
  ]);
}

const images = sizes.map((size) => ({ size, data: png(size) }));
const header = Buffer.alloc(6);
header.writeUInt16LE(0, 0);
header.writeUInt16LE(1, 2);
header.writeUInt16LE(images.length, 4);
let offset = header.length + images.length * 16;
const entries = images.map(({ size, data }) => {
  const entry = Buffer.alloc(16);
  entry[0] = size === 256 ? 0 : size;
  entry[1] = size === 256 ? 0 : size;
  entry[2] = 0;
  entry[3] = 0;
  entry.writeUInt16LE(1, 4);
  entry.writeUInt16LE(32, 6);
  entry.writeUInt32LE(data.length, 8);
  entry.writeUInt32LE(offset, 12);
  offset += data.length;
  return entry;
});

await mkdir(outputDirectory, { recursive: true });
await writeFile(path.join(outputDirectory, 'icon.ico'), Buffer.concat([header, ...entries, ...images.map(({ data }) => data)]));
console.log(`Created studyHack icon with ${images.length} resolutions.`);
