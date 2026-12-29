import { useEffect, useState } from "react";
import { codeOf, fetchBinaryPreview, type BinaryPreviewReply } from "../../api";
import { formatBytes } from "../../lib/format";
import type { AppNavigation } from "../../lib/navigation";
import type { FileContentView } from "../../types";
import type { Hub } from "../../useHub";
import { IconDownload, IconFile, IconImage, IconLock, IconRocket } from "../Icons";
import { EmptyState, ErrorNotice, IdChip, KeyValueGrid } from "../Primitives";

export interface FileNonTextPreviewProps {
  hub: Hub;
  nav: AppNavigation;
  file: FileContentView;
  rawRoute: string;
  onDownloadFile: (path: string) => void;
}

export function FileNonTextPreview({
  hub,
  nav,
  file,
  rawRoute,
  onDownloadFile,
}: FileNonTextPreviewProps) {
  const [imagePreview, setImagePreview] = useState<BinaryPreviewReply | null>(null);
  const [imageLoading, setImageLoading] = useState(false);
  const [imageError, setImageError] = useState("");
  const [imageSize, setImageSize] = useState<{ w: number; h: number } | null>(null);

  // 图片文件自动拉取 Base64 预览（严禁把 SVG 当 HTML 内联渲染）
  useEffect(() => {
    if (file.preview_kind !== "image" || !rawRoute) {
      setImagePreview(null);
      setImageError("");
      setImageLoading(false);
      setImageSize(null);
      return;
    }
    let active = true;
    setImageLoading(true);
    setImageError("");
    setImagePreview(null);
    setImageSize(null);
    void fetchBinaryPreview(rawRoute, hub.generation ?? undefined)
      .then(res => { if (active) setImagePreview(res); })
      .catch(err => { if (active) setImageError(codeOf(err)); })
      .finally(() => { if (active) setImageLoading(false); });
    return () => { active = false; };
  }, [file.path, file.preview_kind, file.commit, file.workspace_revision, rawRoute, hub.generation]);

  if (file.preview_kind === "sensitive") {
    return (
      <div className="ch-file-notice-stage">
        <div className="ch-file-notice-card">
          <div className="ch-row ch-gap-sm">
            <IconLock size={20} />
            <strong style={{ fontSize: 15 }}>此文件属于敏感文件，不可在线预览或打包下载</strong>
          </div>
          <p className="ch-muted" style={{ margin: 0 }}>
            为避免密钥与私密配置泄露，系统已屏蔽该文件的内容读取和下载。请在「发布与环境」中使用加密密钥与环境配置管理相关参数。
          </p>
          <div>
            <button type="button" className="ch-btn ch-btn-primary ch-btn-sm" onClick={() => nav.openDeploy()}>
              <IconRocket size={14} />
              <span>前往发布与环境管理密钥与配置</span>
            </button>
          </div>
        </div>
      </div>
    );
  }

  if (file.preview_kind === "image") {
    return (
      <div className="ch-file-image-stage">
        {imageLoading ? (
          <EmptyState icon={<IconImage size={20} />} title="正在加载图片预览…" />
        ) : imageError ? (
          <div className="ch-file-notice-card">
            <ErrorNotice code={imageError} prefix="加载图片预览失败" />
            <div>
              <button type="button" className="ch-btn ch-btn-sm" onClick={() => onDownloadFile(file.path)}>
                <IconDownload size={14} />
                <span>下载图片到本地</span>
              </button>
            </div>
          </div>
        ) : imagePreview ? (
          <>
            <div className="ch-file-image-frame">
              <img
                src={`data:${imagePreview.content_type};base64,${imagePreview.base64}`}
                alt={file.path}
                onLoad={e => {
                  const img = e.currentTarget;
                  if (img.naturalWidth && img.naturalHeight) {
                    setImageSize({ w: img.naturalWidth, h: img.naturalHeight });
                  }
                }}
              />
            </div>
            <div className="ch-row ch-gap-sm ch-row-wrap">
              <span className="ch-code-tag">{imagePreview.content_type}</span>
              <span className="ch-code-tag">{formatBytes(imagePreview.size_bytes)}</span>
              {imageSize && <span className="ch-code-tag">{imageSize.w} × {imageSize.h}</span>}
              <button type="button" className="ch-btn ch-btn-sm" onClick={() => onDownloadFile(file.path)}>
                <IconDownload size={14} />
                <span>下载图片</span>
              </button>
            </div>
          </>
        ) : null}
      </div>
    );
  }

  return (
    <div className="ch-file-notice-stage">
      <div className="ch-file-notice-card">
        <div className="ch-row ch-gap-sm">
          <IconFile size={20} />
          <strong style={{ fontSize: 15 }}>
            {file.preview_kind === "too_large" ? "文件体积较大，不支持在线文本预览" : "二进制文件，不支持在线文本预览"}
          </strong>
        </div>
        <KeyValueGrid
          items={[
            { label: "文件类型", value: <span className="ch-code-inline">{file.mime_type}</span> },
            { label: "文件体积", value: formatBytes(file.size_bytes) },
            { label: "SHA-256", value: file.sha256 ? <IdChip value={file.sha256} /> : "—" },
          ]}
        />
        <div>
          <button type="button" className="ch-btn ch-btn-primary ch-btn-sm" onClick={() => onDownloadFile(file.path)}>
            <IconDownload size={14} />
            <span>下载到本地</span>
          </button>
        </div>
      </div>
    </div>
  );
}
