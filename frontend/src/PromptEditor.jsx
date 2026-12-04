import { useEffect, useRef, useState } from 'react';
import { TextField } from '@mui/material';
import { Editor, defaultValueCtx, editorViewCtx, editorViewOptionsCtx, rootCtx, serializerCtx } from '@milkdown/kit/core';
import { clipboard } from '@milkdown/kit/plugin/clipboard';
import { history } from '@milkdown/kit/plugin/history';
import { commonmark, imageSchema, remarkPreserveEmptyLinePlugin } from '@milkdown/kit/preset/commonmark';
import { gfm } from '@milkdown/kit/preset/gfm';
import { chainCommands, newlineInCode, splitBlockKeepMarks } from '@milkdown/kit/prose/commands';
import { Plugin } from '@milkdown/kit/prose/state';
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

export default function PromptEditor({ draft, onChange, label, autoFocus, disabled }) {
  const root = useRef(null);
  const latest = useRef(null);
  latest.current = { draft, onChange, disabled };
  const [view, setView] = useState(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let active = true;
    const editor = Editor.make().config(ctx => {
      ctx.set(rootCtx, root.current);
      ctx.set(defaultValueCtx, latest.current.draft);
      ctx.set(editorViewOptionsCtx, {
        editable: () => !latest.current.disabled,
        handleKeyDown: (view, event) => handlePromptKeyDown(event, view),
      });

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
