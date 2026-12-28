"use client";

import Image from "next/image";
import { useEffect, useRef, useState } from "react";
import {
  fetchFeedbackAttachment,
  type FeedbackAttachment,
  type FeedbackMessage,
  type FeedbackStatus,
  type FeedbackType,
} from "../lib/api";
import "./feedback-shared.css";

export const FEEDBACK_MAX_FILES = 3;
export const FEEDBACK_MAX_BYTES = 5 * 1024 * 1024;
const ALLOWED_MIME_OR_EXT = /\.(jpe?g|png|pdf)$/i;
const ALLOWED_MIMES = new Set(["image/jpeg", "image/png", "application/pdf"]);

export function feedbackTypeLabel(type: FeedbackType): string {
  return type === "question" ? "Câu hỏi" : "Góp ý";
}

export function feedbackStatusLabel(status: FeedbackStatus): string {
  return status === "pending" ? "Chờ admin trả lời" : "Đã được trả lời";
}

export function formatFeedbackDateTime(raw: string): string {
  const date = new Date(raw);
  if (Number.isNaN(date.getTime())) return raw;
  return new Intl.DateTimeFormat("vi-VN", {
    dateStyle: "short",
    timeStyle: "short",
  }).format(date);
}

export function formatFeedbackSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

export function hasAdminReplyAfter(messages: FeedbackMessage[], index: number): boolean {
  for (let i = index + 1; i < messages.length; i += 1) {
    if (messages[i].sender === "admin") return true;
  }
  return false;
}

export function validateFeedbackFileSelection(
  incoming: FileList | File[] | null,
  existingCount: number,
): { files: File[]; error: string } {
  if (!incoming || incoming.length === 0) return { files: [], error: "" };
  const list = Array.from(incoming);
  if (existingCount + list.length > FEEDBACK_MAX_FILES) {
    return {
      files: [],
      error: `Mỗi tin nhắn chỉ được đính kèm tối đa ${FEEDBACK_MAX_FILES} tệp (JPG, PNG, PDF).`,
    };
  }
  const accepted: File[] = [];
  for (const file of list) {
    const typeOk = ALLOWED_MIMES.has(file.type) || (!file.type && ALLOWED_MIME_OR_EXT.test(file.name)) || ALLOWED_MIME_OR_EXT.test(file.name);
    if (!typeOk) {
      return { files: [], error: `Tệp "${file.name}" không đúng định dạng JPG, PNG hoặc PDF.` };
    }
    if (file.size <= 0) {
      return { files: [], error: `Tệp "${file.name}" bị rỗng.` };
    }
    if (file.size > FEEDBACK_MAX_BYTES) {
      return { files: [], error: `Tệp "${file.name}" vượt quá giới hạn 5 MB.` };
    }
    accepted.push(file);
  }
  return { files: accepted, error: "" };
}

export function useVisibilityPolling(
  callback: () => void | Promise<void>,
  intervalMs: number,
  enabled: boolean,
  immediateOnMount = false,
) {
  const callbackRef = useRef(callback);

  useEffect(() => {
    callbackRef.current = callback;
  }, [callback]);

  useEffect(() => {
    if (!enabled || typeof document === "undefined") return;

    let timerId: number | null = null;

    const clearTimer = () => {
      if (timerId !== null) {
        window.clearInterval(timerId);
        timerId = null;
      }
    };

    const startTimer = () => {
      clearTimer();
      if (document.visibilityState === "hidden") return;
      timerId = window.setInterval(() => {
        if (document.visibilityState === "hidden") return;
        void callbackRef.current();
      }, intervalMs);
    };

    if (immediateOnMount && document.visibilityState !== "hidden") {
      void callbackRef.current();
    }
    startTimer();

    const handleVisibilityChange = () => {
      if (document.visibilityState === "hidden") {
        clearTimer();
      } else {
        void callbackRef.current();
        startTimer();
      }
    };

    document.addEventListener("visibilitychange", handleVisibilityChange);
    return () => {
      clearTimer();
      document.removeEventListener("visibilitychange", handleVisibilityChange);
    };
  }, [intervalMs, enabled, immediateOnMount]);
}

export function FeedbackAlertBanner({
  variant,
  message,
  onClose,
  autoHideMs = 5000,
  className = "",
}: {
  variant: "success" | "error";
  message: string;
  onClose: () => void;
  autoHideMs?: number;
  className?: string;
}) {
  const onCloseRef = useRef(onClose);

  useEffect(() => {
    onCloseRef.current = onClose;
  }, [onClose]);

  useEffect(() => {
    if (!message || variant !== "success" || autoHideMs <= 0) return;
    const timer = window.setTimeout(() => {
      onCloseRef.current();
    }, autoHideMs);
    return () => window.clearTimeout(timer);
  }, [message, variant, autoHideMs]);

  if (!message) return null;

  return (
    <div
      className={`fb-alert-banner is-${variant}${className ? ` ${className}` : ""}`}
      role={variant === "error" ? "alert" : "status"}
    >
      <span className="fb-alert-icon" aria-hidden="true">
        {variant === "success" ? "✓" : "!"}
      </span>
      <span className="fb-alert-text">{message}</span>
      <button
        type="button"
        className="fb-alert-close"
        aria-label="Đóng thông báo"
        onClick={() => onCloseRef.current()}
      >
        Đóng
      </button>
    </div>
  );
}

type PreviewState = {
  fileName: string;
  mimeType: string;
  objectUrl: string;
} | null;

export function FeedbackAttachmentChips({
  attachments,
  isAdmin = false,
}: {
  attachments: FeedbackAttachment[];
  isAdmin?: boolean;
}) {
  const [loadingId, setLoadingId] = useState<string>("");
  const [error, setError] = useState<string>("");
  const [preview, setPreview] = useState<PreviewState>(null);

  useEffect(() => {
    return () => {
      if (preview?.objectUrl) URL.revokeObjectURL(preview.objectUrl);
    };
  }, [preview]);

  if (!attachments.length) return null;

  async function handleOpen(att: FeedbackAttachment, downloadOnly: boolean) {
    setError("");
    setLoadingId(att.attachment_id);
    try {
      const blob = await fetchFeedbackAttachment(att.attachment_id, isAdmin);
      const url = URL.createObjectURL(blob);
      if (downloadOnly) {
        const anchor = document.createElement("a");
        anchor.href = url;
        anchor.download = att.file_name;
        document.body.appendChild(anchor);
        anchor.click();
        anchor.remove();
        setTimeout(() => URL.revokeObjectURL(url), 10_000);
        return;
      }
      setPreview((prev) => {
        if (prev?.objectUrl) URL.revokeObjectURL(prev.objectUrl);
        return { fileName: att.file_name, mimeType: att.mime_type, objectUrl: url };
      });
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Không thể tải tệp đính kèm");
    } finally {
      setLoadingId("");
    }
  }

  function closePreview() {
    setPreview((prev) => {
      if (prev?.objectUrl) URL.revokeObjectURL(prev.objectUrl);
      return null;
    });
  }

  return (
    <div className="fb-attachments-wrap">
      <div className="fb-attachment-list">
        {attachments.map((att) => (
          <div className="fb-attachment-chip" key={att.attachment_id}>
            <button
              type="button"
              className="fb-attachment-open"
              disabled={loadingId === att.attachment_id}
              onClick={() => void handleOpen(att, false)}
              title="Xem tệp đính kèm"
            >
              <span>{att.mime_type === "application/pdf" ? "PDF" : "IMG"}</span>
              <strong>{att.file_name}</strong>
              <small>{formatFeedbackSize(att.size_bytes)}</small>
            </button>
            <button
              type="button"
              className="fb-attachment-dl"
              disabled={loadingId === att.attachment_id}
              onClick={() => void handleOpen(att, true)}
              aria-label={`Tải xuống ${att.file_name}`}
              title="Tải xuống"
            >
              ↓
            </button>
          </div>
        ))}
      </div>
      {error ? <p className="fb-inline-error">{error}</p> : null}

      {preview ? (
        <div
          className="fb-preview-backdrop"
          role="dialog"
          aria-modal="true"
          aria-label={`Xem trước ${preview.fileName}`}
          onClick={(event) => {
            if (event.target === event.currentTarget) closePreview();
          }}
        >
          <div className="fb-preview-modal">
            <div className="fb-preview-head">
              <strong>{preview.fileName}</strong>
              <div className="fb-preview-actions">
                <a href={preview.objectUrl} download={preview.fileName}>Tải xuống</a>
                <button type="button" onClick={closePreview}>Đóng</button>
              </div>
            </div>
            <div className="fb-preview-body">
              {preview.mimeType.startsWith("image/") ? (
                <Image
                  src={preview.objectUrl}
                  alt={preview.fileName}
                  width={900}
                  height={700}
                  unoptimized
                  style={{ width: "auto", height: "auto", maxWidth: "100%", maxHeight: "100%" }}
                />
              ) : (
                <iframe src={preview.objectUrl} title={preview.fileName} />
              )}
            </div>
          </div>
        </div>
      ) : null}
    </div>
  );
}

export function FeedbackFilePicker({
  files,
  maxAllowed = FEEDBACK_MAX_FILES,
  disabled = false,
  onChange,
  onError,
}: {
  files: File[];
  maxAllowed?: number;
  disabled?: boolean;
  onChange: (next: File[]) => void;
  onError: (msg: string) => void;
}) {
  const inputRef = useRef<HTMLInputElement>(null);

  function handleSelect(fileList: FileList | null) {
    const check = validateFeedbackFileSelection(fileList, files.length);
    if (check.error) {
      onError(check.error);
    } else if (files.length + check.files.length > maxAllowed) {
      onError(`Chỉ được đính kèm tối đa ${maxAllowed} tệp cho tin nhắn này.`);
    } else if (check.files.length) {
      onError("");
      onChange([...files, ...check.files]);
    }
    if (inputRef.current) inputRef.current.value = "";
  }

  return (
    <div className="fb-file-picker">
      <div className="fb-file-picker-row">
        <input
          ref={inputRef}
          type="file"
          accept=".jpg,.jpeg,.png,.pdf,image/jpeg,image/png,application/pdf"
          multiple
          disabled={disabled || files.length >= maxAllowed}
          onChange={(event) => handleSelect(event.target.files)}
          className="fb-file-input-hidden"
        />
        <button
          type="button"
          className="fb-file-trigger"
          disabled={disabled || files.length >= maxAllowed}
          onClick={() => inputRef.current?.click()}
        >
          + Đính kèm tệp ({files.length}/{maxAllowed})
        </button>
        <span className="fb-file-hint">JPG, PNG, PDF · tối đa 5 MB/tệp · tự động xóa metadata</span>
      </div>
      {files.length > 0 ? (
        <ul className="fb-selected-files">
          {files.map((file, index) => (
            <li key={`${file.name}-${file.size}-${index}`}>
              <span>{file.name}</span>
              <small>{formatFeedbackSize(file.size)}</small>
              <button
                type="button"
                aria-label={`Bỏ tệp ${file.name}`}
                onClick={() => onChange(files.filter((_, i) => i !== index))}
              >
                ×
              </button>
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}
