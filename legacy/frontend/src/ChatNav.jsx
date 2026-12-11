import { useState } from 'react';
import { IconButton, Tooltip } from '@mui/material';
import { BookmarkBorderRounded, BookmarkRounded, KeyboardArrowDownRounded,
  KeyboardArrowUpRounded } from '@mui/icons-material';

// Bỏ ký hiệu Markdown để xem trước câu hỏi / câu trả lời thành một dòng chữ.
function plain(text) {
  return text.replace(/```[\s\S]*?```/g, ' ').replace(/!?\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/[*_`#>|~]+/g, '').replace(/\s+/g, ' ').trim();
}

// Mỗi vạch là một câu hỏi; hover hoặc focus vạch để xem trước, bấm để cuộn tới câu hỏi đó.
// Bấm xong thì ẩn thẻ xem trước cho tới khi chuột rời vạch đó.
export function TurnNav({ turns, visible, onJump, onBookmark, bookmarkDisabled, t }) {
  const [dismissed, setDismissed] = useState(null);
  if (turns.length < 2) return null;
  const jump = index => {
    setDismissed(index);
    onJump(index);
  };
  return <nav className="turn-nav" aria-label={t('turnNav')}>
    <ol>
      {turns.map(({ index, question, answer, bookmarked }) => {
        const title = plain(question);
        const className = [bookmarked && 'turn--bookmarked', dismissed === index && 'turn--dismissed'].filter(Boolean).join(' ');
        return <li key={index} className={className || undefined} onMouseLeave={() => setDismissed(null)}>
          <button type="button" className="turn-tick" aria-label={title.slice(0, 120)}
            aria-current={visible.includes(index) ? 'true' : undefined} onClick={() => jump(index)} />
          <div className="turn-card">
            <div className="turn-card-body" onClick={() => jump(index)}>
              <div className="turn-card-head">
                <strong aria-hidden="true">{title}</strong>
                <IconButton size="small" aria-pressed={Boolean(bookmarked)} disabled={bookmarkDisabled}
                  aria-label={t(bookmarked ? 'removeBookmark' : 'bookmark')}
                  onClick={event => { event.stopPropagation(); onBookmark(index); }}>
                  {bookmarked ? <BookmarkRounded fontSize="small" /> : <BookmarkBorderRounded fontSize="small" />}
                </IconButton>
              </div>
              {answer && <p aria-hidden="true">{plain(answer)}</p>}
            </div>
          </div>
        </li>;
      })}
    </ol>
  </nav>;
}

// Nút lên đầu nằm giữa mép trên, nút xuống cuối nằm giữa mép dưới vùng chat.
export function ScrollJump({ showTop, showBottom, onTop, onBottom, t }) {
  return <>
    {showTop && <Tooltip title={t('scrollTop')} placement="bottom">
      <IconButton className="scroll-jump scroll-jump--top" aria-label={t('scrollTop')} onClick={onTop}>
        <KeyboardArrowUpRounded />
      </IconButton>
    </Tooltip>}
    {showBottom && <Tooltip title={t('scrollBottom')} placement="top">
      <IconButton className="scroll-jump scroll-jump--bottom" aria-label={t('scrollBottom')} onClick={onBottom}>
        <KeyboardArrowDownRounded />
      </IconButton>
    </Tooltip>}
  </>;
}
