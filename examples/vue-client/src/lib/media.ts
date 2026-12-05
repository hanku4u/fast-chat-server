// Media: uploads, and downloads through the authenticated media API
// (/_matrix/client/v1/media). An <img src> can't send an Authorization header, so
// files are fetched with the access token and shown through blob: URLs.
import { me } from "./session";

const cache = new Map<string, Promise<string>>();

export function mediaUrl(mxc: string): Promise<string> {
  let url = cache.get(mxc);
  if (!url) {
    url = (async () => {
      const c = me();
      // Built by hand: the SDK's mxcUrlToHttp resolves an absolute path against the
      // base URL and so drops a path prefix such as /chat.
      const m = /^mxc:\/\/([^/]+)\/([^/?#]+)$/.exec(mxc);
      if (!m) throw new Error(`not a media URL: ${mxc}`);
      const base = c.baseUrl.replace(/\/+$/, "");
      const http = `${base}/_matrix/client/v1/media/download/${encodeURIComponent(m[1])}/${encodeURIComponent(m[2])}`;
      const res = await fetch(http, {
        headers: { Authorization: `Bearer ${c.getAccessToken()}` },
      });
      if (!res.ok) throw new Error(res.status === 404 ? "Media not available" : `HTTP ${res.status}`);
      return URL.createObjectURL(await res.blob());
    })();
    cache.set(mxc, url);
    url.catch(() => cache.delete(mxc));
  }
  return url;
}

export function formatSize(bytes?: number): string {
  if (bytes === undefined) return "";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

async function imageSize(file: File): Promise<{ w: number; h: number } | undefined> {
  if (!file.type.startsWith("image/")) return undefined;
  try {
    const bitmap = await createImageBitmap(file);
    const size = { w: bitmap.width, h: bitmap.height };
    bitmap.close();
    return size;
  } catch {
    return undefined;
  }
}

/** Upload a file and return the content of the m.room.message to send. */
export async function uploadMessageContent(file: File): Promise<Record<string, unknown>> {
  const c = me();
  const { content_uri } = await c.uploadContent(file, { name: file.name, type: file.type });
  const size = await imageSize(file);
  const isImage = file.type.startsWith("image/") && !!size;
  return {
    msgtype: isImage ? "m.image" : "m.file",
    body: file.name,
    filename: file.name,
    url: content_uri,
    info: { mimetype: file.type || "application/octet-stream", size: file.size, ...size },
  };
}

export async function uploadAvatar(file: File): Promise<string> {
  const { content_uri } = await me().uploadContent(file, { name: file.name, type: file.type });
  return content_uri;
}
