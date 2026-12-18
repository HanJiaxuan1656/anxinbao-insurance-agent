import { DeleteOutlined, EditOutlined, MessageOutlined, PlusOutlined } from '@ant-design/icons';
import { Button, Empty, Input, Modal, Pagination, Popconfirm, Spin } from 'antd';

import type { ChatThread } from '../../types';
import { formatThreadTime } from './advisorFormatters';

interface ThreadSidebarProps {
  threads: ChatThread[];
  activeThreadId: string | null;
  loadingThreads: boolean;
  threadPage: number;
  threadTotal: number;
  renamingThread: ChatThread | null;
  renameTitle: string;
  onNewThread: () => void;
  onOpenThread: (threadId: string) => void;
  onStartRename: (thread: ChatThread) => void;
  onChangeRenameTitle: (title: string) => void;
  onConfirmRename: () => void;
  onCancelRename: () => void;
  onDeleteThread: (threadId: string) => void;
  onChangePage: (page: number) => void;
}

export function ThreadSidebar({
  threads,
  activeThreadId,
  loadingThreads,
  threadPage,
  threadTotal,
  renamingThread,
  renameTitle,
  onNewThread,
  onOpenThread,
  onStartRename,
  onChangeRenameTitle,
  onConfirmRename,
  onCancelRename,
  onDeleteThread,
  onChangePage,
}: ThreadSidebarProps) {
  return (
    <>
      <aside className="thread-panel">
        <Button block type="primary" icon={<PlusOutlined />} onClick={onNewThread}>
          新建咨询
        </Button>
        <div className="thread-list">
          {loadingThreads ? <Spin /> : null}
          {!loadingThreads && threads.length === 0 ? <Empty description="暂无会话" /> : null}
          {threads.map((thread) => (
            <div
              className={thread.id === activeThreadId ? 'thread-item is-active' : 'thread-item'}
              key={thread.id}
            >
              <button type="button" onClick={() => onOpenThread(thread.id)}>
                <MessageOutlined />
                <span className="thread-text">
                  <strong>{thread.title}</strong>
                  <small>{formatThreadTime(thread.created_at)}</small>
                </span>
              </button>
              <div className="thread-actions">
                <Button
                  type="text"
                  size="small"
                  icon={<EditOutlined />}
                  onClick={() => onStartRename(thread)}
                />
                <Popconfirm
                  title="删除会话"
                  description="删除后会同时清理该会话的历史状态。"
                  okText="删除"
                  cancelText="取消"
                  onConfirm={() => onDeleteThread(thread.id)}
                >
                  <Button type="text" danger size="small" icon={<DeleteOutlined />} />
                </Popconfirm>
              </div>
            </div>
          ))}
        </div>
        <div className="thread-pagination">
          <Pagination
            current={threadPage}
            pageSize={20}
            total={threadTotal}
            size="small"
            showSizeChanger={false}
            onChange={onChangePage}
          />
        </div>
      </aside>
      <Modal
        open={renamingThread !== null}
        title="重命名会话"
        okText="保存"
        cancelText="取消"
        onOk={onConfirmRename}
        onCancel={onCancelRename}
      >
        <Input
          value={renameTitle}
          maxLength={80}
          placeholder="请输入会话名称"
          onChange={(event) => onChangeRenameTitle(event.target.value)}
          onPressEnter={onConfirmRename}
        />
      </Modal>
    </>
  );
}
