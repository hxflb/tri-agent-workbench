import { useLayoutEffect, useRef, useState } from 'react';

export function SessionDeleteDialog({task, disabled, deleting, error, onCancel, onConfirm}: {
  task: string; disabled: boolean; deleting: boolean; error: string; onCancel: () => void; onConfirm: (deleteNative: boolean) => void;
}) {
  const [deleteNative, setDeleteNative] = useState(false);
  const dialogRef = useRef<HTMLDialogElement>(null);
  const cancelRef = useRef<HTMLButtonElement>(null);
  useLayoutEffect(() => {
    const dialog = dialogRef.current!;
    dialog.showModal();
    cancelRef.current?.focus();
    return () => dialog.close();
  }, []);

  return <dialog ref={dialogRef} className="session-delete-dialog" aria-labelledby="session-delete-heading"
    aria-describedby="session-delete-description" aria-busy={deleting}
    onCancel={event => { event.preventDefault(); if (!deleting) onCancel(); }}>
    <h2 id="session-delete-heading">永久删除会话？</h2>
    <p className="session-delete-title">{task}</p>
    <p id="session-delete-description">删除后无法恢复工作台中的会话记录。项目文件和附件原文件不会被删除。</p>
    <label className="session-delete-native">
      <input type="checkbox" checked={deleteNative} disabled={disabled} onChange={event => setDeleteNative(event.target.checked)}
        aria-describedby="session-delete-native-hint" />
      <span>同时永久删除关联的 Harness 会话</span>
    </label>
    <small id="session-delete-native-hint">仅支持通过原生接口按 ID 删除的 Codex 会话；有不支持的关联会话时，请取消勾选，仅删除工作台记录。</small>
    {error && <div className="session-delete-error" role="alert">{error}</div>}
    <div className="session-delete-actions">
      <button type="button" ref={cancelRef} disabled={deleting} onClick={onCancel}>取消</button>
      <button type="button" className="danger-button" disabled={disabled} onClick={() => onConfirm(deleteNative)}>{deleting ? '正在删除…' : '删除会话'}</button>
    </div>
  </dialog>;
}
