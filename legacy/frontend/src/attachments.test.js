import assert from 'node:assert/strict';
import test from 'node:test';
import { addAttachments, fileKind, MAX_FILES } from './attachments.js';

const file = (bytes, name = 'a.bin') => new File([new Uint8Array(bytes)], name);
const text = (value, name = 'a.txt') => new File([value], name);

test('recognises images and PDF by content, not by name', () => {
  assert.deepEqual(fileKind(new Uint8Array([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 1])), { kind: 'image', mediaType: 'image/png' });
  assert.deepEqual(fileKind(new TextEncoder().encode('RIFF\0\0\0\0WEBPVP8 ')), { kind: 'image', mediaType: 'image/webp' });
  assert.deepEqual(fileKind(new TextEncoder().encode('%PDF-1.7\n')), { kind: 'pdf', mediaType: 'application/pdf' });
  assert.deepEqual(fileKind(new TextEncoder().encode('Tên,Email\nAn,an@mail.example')), { kind: 'text', mediaType: 'text/plain' });
});

test('rejects binary files that are neither text, image nor PDF', () => {
  assert.throws(() => fileKind(new Uint8Array([0x50, 0x4b, 0x03, 0x04, 0xff, 0xfe])), /unsupportedFile/);
  assert.throws(() => fileKind(new TextEncoder().encode('a\0b')), /unsupportedFile/);
  assert.throws(() => fileKind(new TextEncoder().encode('  \n')), /emptyFile/);
});

test('reads files to base64 and keeps the first error', async () => {
  const { attachments, error } = await addAttachments([], [text('Xin chào', 'note.txt'), file([0xff, 0xfe, 0x00]),
    file([0xff, 0xd8, 0xff, 0xe0], 'a.jpg')]);
  assert.equal(error, 'unsupportedFile');
  assert.deepEqual(attachments.map(({ name, kind, media_type }) => [name, kind, media_type]),
    [['note.txt', 'text', 'text/plain'], ['a.jpg', 'image', 'image/jpeg']]);
  assert.equal(Buffer.from(attachments[0].data, 'base64').toString(), 'Xin chào');
  assert.equal(attachments[1].preview, 'data:image/jpeg;base64,/9j/4A==');
});

test('stops at the file limit', async () => {
  const { attachments, error } = await addAttachments([], Array.from({ length: MAX_FILES + 1 }, (_, i) => text(`${i}`)));
  assert.equal(attachments.length, MAX_FILES);
  assert.equal(error, 'tooManyFiles');
});
