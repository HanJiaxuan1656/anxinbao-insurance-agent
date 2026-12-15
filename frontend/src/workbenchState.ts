/** 每次打开都创建独立的编辑上下文。同一编号关闭再打开也属于另一次编辑。 */
export function createEditorScope() {
  let editor: { id: string } | null = null;
  let listVersion = 0;
  return {
    open(id: string) { editor = { id }; },
    close() { editor = null; },
    changeList() { listVersion += 1; },
    reset() { editor = null; listVersion += 1; },
    capture() {
      const opened = editor;
      const version = listVersion;
      return {
        id: opened?.id,
        isCurrent: () => opened !== null && opened === editor,
        sameList: () => version === listVersion,
      };
    },
  };
}
