// Tệp đính kèm của ô soạn. Giới hạn và cách nhận loại tệp giống backend (web/app.py: file_kind,
// checked_attachments): ảnh PNG / JPEG / GIF / WebP và PDF gửi nguyên lên provider (proxy không quét được),
// tệp còn lại phải là chữ UTF-8 để proxy che dữ liệu như câu hỏi.
export const MAX_FILES = 5;
export const MAX_FILE_BYTES = 10 * 1024 * 1024;
export const MAX_FILES_BYTES = 20 * 1024 * 1024;
export const MAX_TEXT_FILE_BYTES = 2 * 1024 * 1024;

const IMAGE_TYPES = [[[0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a], 'image/png'], [[0xff, 0xd8, 0xff], 'image/jpeg'],
  [[...'GIF87a'].map(c => c.charCodeAt(0)), 'image/gif'], [[...'GIF89a'].map(c => c.charCodeAt(0)), 'image/gif']];

const startsWith = (bytes, prefix, offset = 0) => prefix.every((byte, i) => bytes[offset + i] === byte);
const ascii = text => [...text].map(c => c.charCodeAt(0));

export function fileKind(bytes) {
  for (const [magic, mediaType] of IMAGE_TYPES) {
    if (startsWith(bytes, magic)) return { kind: 'image', mediaType };
  }
  if (startsWith(bytes, ascii('RIFF')) && startsWith(bytes, ascii('WEBP'), 8)) return { kind: 'image', mediaType: 'image/webp' };
  if (startsWith(bytes, ascii('%PDF-'))) return { kind: 'pdf', mediaType: 'application/pdf' };
  let text;
  try {
    text = new TextDecoder('utf-8', { fatal: true }).decode(bytes);
  } catch {
    throw new Error('unsupportedFile');
  }
  if (text.includes('\0')) throw new Error('unsupportedFile');
  if (!text.trim()) throw new Error('emptyFile');
  if (bytes.length > MAX_TEXT_FILE_BYTES) throw new Error('fileTooLarge');
  return { kind: 'text', mediaType: 'text/plain' };
}

function base64(bytes) {
  let binary = '';
  for (let i = 0; i < bytes.length; i += 0x8000) binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return btoa(binary);
}

// File của trình duyệt -> { name, size, kind, media_type, data (base64), preview (data URL của ảnh) }.
export async function readAttachment(file) {
  if (!file.size) throw new Error('emptyFile');
  if (file.size > MAX_FILE_BYTES) throw new Error('fileTooLarge');
  const bytes = new Uint8Array(await file.arrayBuffer());
  const { kind, mediaType } = fileKind(bytes);
  const data = base64(bytes);
  return { name: file.name.trim().replace(/\s+/g, ' ') || 'file', size: bytes.length, kind, media_type: mediaType, data,
    ...(kind === 'image' && { preview: `data:${mediaType};base64,${data}` }) };
}

// Thêm tệp mới vào danh sách đang soạn; lỗi đầu tiên (nếu có) trả về để hiện cho người dùng.
export async function addAttachments(current, files) {
  const next = [...current];
  let error = '';
  for (const file of files) {
    if (next.length >= MAX_FILES) {
      error ||= 'tooManyFiles';
      break;
    }
    try {
      const item = await readAttachment(file);
      if (next.reduce((total, other) => total + other.size, item.size) > MAX_FILES_BYTES) throw new Error('fileTooLarge');
      next.push(item);
    } catch (failure) {
      error ||= failure.message;
    }
  }
  return { attachments: next, error };
}

export function formatSize(bytes) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}
