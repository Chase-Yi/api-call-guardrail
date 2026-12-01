// Minimal tar reader for GitHub's codeload tarballs. Handles ustar headers,
// GNU long names ('L'), and pax extended headers ('x'/'g') — the only entry
// types GitHub emits. No dependencies.

const BLOCK = 512;

function readString(buffer, start, length) {
  const slice = buffer.subarray(start, start + length);
  const end = slice.indexOf(0);
  return slice.toString('utf-8', 0, end === -1 ? slice.length : end);
}

function readOctal(buffer, start, length) {
  const text = readString(buffer, start, length).trim();
  if (!text) return 0;
  const value = Number.parseInt(text, 8);
  return Number.isFinite(value) ? value : 0;
}

function readSize(buffer, start, length) {
  // GNU base-256 encoding for very large entries; GitHub does not use it for
  // our repository, but a clear error beats a silent misparse.
  if (buffer[start] & 0x80) {
    let value = 0;
    for (let index = start + 1; index < start + length; index += 1) {
      value = value * 256 + buffer[index];
    }
    return value;
  }
  return readOctal(buffer, start, length);
}

function parsePax(content, into) {
  let offset = 0;
  while (offset < content.length) {
    const space = content.indexOf(0x20, offset);
    if (space === -1) break;
    const length = Number.parseInt(content.toString('utf-8', offset, space), 10);
    if (!Number.isFinite(length) || length <= 0) break;
    const record = content.subarray(space + 1, offset + length - 1).toString('utf-8');
    const equals = record.indexOf('=');
    if (equals > 0) {
      const key = record.slice(0, equals);
      const value = record.slice(equals + 1);
      if (key === 'path') into.path = value;
      else if (key === 'size') into.size = Number.parseInt(value, 10);
    }
    offset += length;
  }
}

/**
 * @param {Buffer} buffer uncompressed tar
 * @returns {Array<{ name: string, type: string, mode: number, content: Buffer }>}
 */
export function parseTar(buffer) {
  const entries = [];
  let offset = 0;
  let longName = null;
  let pax = null;

  while (offset + BLOCK <= buffer.length) {
    const header = buffer.subarray(offset, offset + BLOCK);
    // A zeroed block marks the end of the archive.
    if (header.every((byte) => byte === 0)) break;

    const name = readString(header, 0, 100);
    const mode = readOctal(header, 100, 8);
    const size = readSize(header, 124, 12);
    const type = header.toString('ascii', 156, 157);
    const prefix = readString(header, 345, 155);

    const dataStart = offset + BLOCK;
    const dataEnd = dataStart + size;
    if (dataEnd > buffer.length) break;
    const content = buffer.subarray(dataStart, dataEnd);

    if (type === 'x' || type === 'X') {
      pax = pax || {};
      parsePax(content, pax);
    } else if (type === 'g') {
      // Global pax header: no entry payload we need.
    } else if (type === 'L') {
      longName = content.toString('utf-8').replace(/\0+$/, '');
    } else {
      let fullName = prefix ? `${prefix}/${name}` : name;
      if (longName) fullName = longName;
      if (pax && pax.path) fullName = pax.path;
      const effectiveSize = pax && Number.isFinite(pax.size) ? pax.size : size;
      const isFile = type === '0' || type === '\0' || type === '';
      if (isFile || type === '5') {
        entries.push({
          name: fullName.replace(/^\.\//, ''),
          type: isFile ? 'file' : 'directory',
          mode: mode & 0o777,
          content: isFile ? buffer.subarray(dataStart, dataStart + effectiveSize) : Buffer.alloc(0),
        });
      }
      longName = null;
      pax = null;
    }

    offset = dataStart + Math.ceil(size / BLOCK) * BLOCK;
  }

  return entries;
}
