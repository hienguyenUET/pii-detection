import { useEffect, useRef, useState } from 'react';
import { TextField } from '@mui/material';
import { Editor, defaultValueCtx, editorViewCtx, editorViewOptionsCtx, parserCtx, remarkStringifyOptionsCtx, rootCtx,
  serializerCtx } from '@milkdown/kit/core';
import { clipboard } from '@milkdown/kit/plugin/clipboard';
import { history } from '@milkdown/kit/plugin/history';
import { commonmark, imageSchema, remarkPreserveEmptyLinePlugin } from '@milkdown/kit/preset/commonmark';
import { gfm } from '@milkdown/kit/preset/gfm';
import { chainCommands, newlineInCode, splitBlockKeepMarks } from '@milkdown/kit/prose/commands';
import { Plugin, Selection } from '@milkdown/kit/prose/state';
import { $prose } from '@milkdown/kit/utils';
import '@milkdown/kit/prose/view/style/prosemirror.css';

const promptMarkdown = commonmark.filter(plugin => !remarkPreserveEmptyLinePlugin.includes(plugin));
const insertPromptLine = chainCommands(newlineInCode, splitBlockKeepMarks);

function handlePromptKeyDown(event, view) {
  if (event.key !== 'Enter' || event.isComposing || event.keyCode === 229 || view?.composing) return false;
  if (!event.ctrlKey && !event.metaKey) {
    if (event.altKey) return false;
    if (event.shiftKey) return view ? insertPromptLine(view.state, view.dispatch) : false;
    const cursor = view?.state.selection.$head;
    for (let depth = cursor?.depth ?? 0; depth > 0; depth--) {
      const { name } = cursor.node(depth).type;
      if (name === 'bullet_list' || name === 'ordered_list') return false;
    }
  }
  event.preventDefault();
  (view?.dom ?? event.target).closest('form')?.requestSubmit();
  return true;
}

// ↑ ở dòng đầu lấy câu hỏi trước đó (mới nhất trước), ↓ ở dòng cuối đi tới câu sau rồi trả lại bản nháp.
// Khi đang xem một câu hỏi cũ chưa sửa thì ↑ / ↓ luôn chuyển câu, kể cả câu dài nhiều dòng.
function recallKey(event, view, browsing) {
  if (event.isComposing || event.shiftKey || event.altKey || event.ctrlKey || event.metaKey) return 0;
  const direction = { ArrowUp: -1, ArrowDown: 1 }[event.key];
  const { selection, doc } = view.state;
  if (!direction || !selection.empty) return 0;
  if (browsing) return direction;
  const edge = direction < 0 ? Selection.atStart(doc) : Selection.atEnd(doc);
  const sameBlock = selection.$head.start() === edge.$head.start();
  return sameBlock && view.endOfTextblock(direction < 0 ? 'up' : 'down') ? direction : 0;
}

export default function PromptEditor({ draft, onChange, label, autoFocus, disabled, questions }) {
  const root = useRef(null);
  const latest = useRef(null);
  latest.current = { draft, onChange, disabled, questions };
  // index: câu hỏi đang hiện (null = bản nháp); saved: bản nháp trước khi bấm ↑.
  const recall = useRef({ index: null, saved: '', applying: false });
  const [view, setView] = useState(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let active = true;
    let editorCtx;

    function recallQuestion(view, event) {
      const state = recall.current;
      const direction = recallKey(event, view, state.index !== null);
      const { questions, draft: current } = latest.current;
      const next = (state.index ?? questions.length) + direction;
      if (!direction) return false;
      if (next < 0 || next > questions.length) {
        // Đang ở câu hỏi cũ nhất thì ↑ thêm không làm gì, con trỏ giữ nguyên chỗ cũ.
        if (state.index === null) return false;
        event.preventDefault();
        return true;
      }
      if (state.index === null) state.saved = current;
      state.index = next === questions.length ? null : next;
      const doc = editorCtx.get(parserCtx)(state.index === null ? state.saved : questions[next]);
      const tr = view.state.tr.replaceWith(0, view.state.doc.content.size, doc.content);
      state.applying = true;
      view.dispatch(tr.setSelection(Selection.atEnd(tr.doc)).scrollIntoView());
      state.applying = false;
      event.preventDefault();
      return true;
    }

    const editor = Editor.make().config(ctx => {
      editorCtx = ctx;
      ctx.set(rootCtx, root.current);
      ctx.set(defaultValueCtx, latest.current.draft);
      ctx.set(editorViewOptionsCtx, {
        editable: () => !latest.current.disabled,
        handleKeyDown: (view, event) => recallQuestion(view, event) || handlePromptKeyDown(event, view),
      });

      // Không escape "@" (an.nguyen\@mail.example): câu hỏi tới proxy đúng như người dùng gõ để email được nhận ra
      // và che. Email trong câu trả lời Markdown thì thành link mailto, không sao.
      ctx.update(remarkStringifyOptionsCtx, options => ({ ...options, handlers: { ...options.handlers,
        text: (node, parent, state, info) => {
          const unsafe = state.unsafe;
          state.unsafe = unsafe.filter(pattern => pattern.character !== '@');
          try {
            return options.handlers.text(node, parent, state, info);
          } finally {
            state.unsafe = unsafe;
          }
        } } }));

      // Giữ URL ảnh trong Markdown mà không tải ảnh từ máy chủ bên ngoài.
      ctx.update(imageSchema.key, getSchema => schemaCtx => {
        const schema = getSchema(schemaCtx);
        return {
          ...schema,
          parseDOM: [...schema.parseDOM, {
            tag: 'span[data-image-url]',
            getAttrs: element => ({ src: element.dataset.imageUrl, alt: element.textContent, title: element.dataset.imageTitle ?? '' }),
          }],
          toDOM: ({ attrs }) => ['span', { 'data-image-url': attrs.src, 'data-image-title': attrs.title }, attrs.alt],
        };
      });
    }).use(promptMarkdown).use(gfm).use(history).use(clipboard).use($prose(ctx => new Plugin({
      view: () => ({
        update(next, previous) {
          if (active && !next.state.doc.eq(previous.doc)) {
            if (!recall.current.applying) recall.current.index = null;
            latest.current.onChange(ctx.get(serializerCtx)(next.state.doc));
          }
        },
      }),
    })));
    const ready = editor.create();
    ready.then(() => {
      if (active) setView(editor.action(ctx => ctx.get(editorViewCtx)));
    }, () => {
      if (active) setFailed(true);
    });
    return () => {
      active = false;
      void ready.then(() => editor.destroy(), () => {});
    };
  }, []);

  useEffect(() => {
    view?.setProps({ attributes: {
      class: 'markdown composer-editor',
      'aria-label': label,
      'aria-multiline': 'true',
      'aria-readonly': String(disabled),
      'data-placeholder': label,
    } });
  }, [view, label, disabled]);

  useEffect(() => {
    if (autoFocus && !disabled) view?.focus();
  }, [view, autoFocus, disabled]);

  return failed ? <TextField value={draft} onChange={event => onChange(event.target.value)} placeholder={label}
    autoFocus={autoFocus} disabled={disabled} fullWidth multiline maxRows={5} variant="standard"
    onKeyDown={event => handlePromptKeyDown(event.nativeEvent)}
    slotProps={{ input: { disableUnderline: true }, htmlInput: { 'aria-label': label } }} className="prompt-input" />
    : <div ref={root} className="prompt-input" />;
}
