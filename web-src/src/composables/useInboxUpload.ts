/** 活动现场图片预处理（PC / 移动 PWA 共用）：长边 ≤ 1600px 压缩 + 可选时间地点水印。 */

export function formatWatermarkTime(d: Date): string {
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

export function loadImageFromFile(file: File): Promise<HTMLImageElement> {
  return new Promise((resolve, reject) => {
    const url = URL.createObjectURL(file);
    const img = new Image();
    img.onload = () => {
      URL.revokeObjectURL(url);
      resolve(img);
    };
    img.onerror = () => {
      URL.revokeObjectURL(url);
      reject(new Error('图片解码失败'));
    };
    img.src = url;
  });
}

export async function compressAndWatermarkImage(
  file: File,
  opts?: { maxSide?: number; quality?: number; watermarkText?: string },
): Promise<File> {
  if (!file.type.startsWith('image/')) return file;
  const lowType = file.type.toLowerCase();
  if (lowType === 'image/gif' || lowType === 'image/svg+xml') return file;
  let canvas: HTMLCanvasElement | null = null;
  try {
    const img = await loadImageFromFile(file);
    const srcW = img.naturalWidth || img.width;
    const srcH = img.naturalHeight || img.height;
    const maxSide = opts?.maxSide ?? 1600;
    const ratio = Math.min(1, maxSide / Math.max(srcW, srcH));
    const w = Math.max(1, Math.round(srcW * ratio));
    const h = Math.max(1, Math.round(srcH * ratio));
    canvas = document.createElement('canvas');
    canvas.width = w;
    canvas.height = h;
    const ctx = canvas.getContext('2d');
    if (!ctx) return file;
    ctx.fillStyle = '#ffffff';
    ctx.fillRect(0, 0, w, h);
    ctx.drawImage(img, 0, 0, w, h);

    const text = (opts?.watermarkText || '').trim();
    if (text) {
      const fontSize = Math.max(14, Math.round(w * 0.032));
      ctx.font = `600 ${fontSize}px -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", sans-serif`;
      const padding = Math.round(fontSize * 0.5);
      const metrics = ctx.measureText(text);
      const barW = Math.min(w - padding * 2, Math.ceil(metrics.width) + padding * 2);
      const barH = fontSize + padding * 2;
      const x = padding;
      const y = Math.max(padding, h - barH - padding);
      ctx.fillStyle = 'rgba(0, 0, 0, 0.42)';
      ctx.fillRect(x, y, barW, barH);
      ctx.fillStyle = 'rgba(255, 255, 255, 0.94)';
      ctx.textBaseline = 'middle';
      ctx.fillText(text, x + padding, y + barH / 2, Math.max(10, barW - padding * 2));
    }

    const blob = await new Promise<Blob | null>((resolve) => {
      canvas?.toBlob((b) => resolve(b), 'image/jpeg', opts?.quality ?? 0.82);
    });
    if (!blob) return file;
    if (!text && blob.size >= file.size && ratio === 1) return file;
    const base = file.name.replace(/\.[^.]+$/, '') || 'photo';
    return new File([blob], `${base}.jpg`, { type: 'image/jpeg', lastModified: Date.now() });
  } catch {
    return file;
  } finally {
    if (canvas) {
      canvas.width = 0;
      canvas.height = 0;
    }
  }
}
