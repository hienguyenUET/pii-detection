import { languages, translator } from './i18n.js';

const TRANSLATORS = Object.keys(languages).map(translator);

// Chữ trong nút giữ nguyên kích thước dù chữ đổi (đổi ngôn ngữ, "Đang tải…", số đếm):
// mọi biến thể (keys ở cả ba ngôn ngữ + texts) nằm chồng ẩn trong cùng một ô grid, ô lấy cỡ biến thể lớn nhất.
// values dùng cho chỗ trống {name} của biến thể; số nên lấy giá trị rộng nhất có thể (vd. 88).
export default function FixedLabel({ keys = [], values, texts = [], children }) {
  const variants = [...new Set([...keys.flatMap(key => TRANSLATORS.map(t => t(key, values))), ...texts])];
  return <span className="fixed-label">
    {variants.map(text => <span key={text} className="fixed-label-ghost" aria-hidden="true">{text}</span>)}
    <span>{children}</span>
  </span>;
}
