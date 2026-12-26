import { ApiError } from "./api";

export function fileSize(bytes: number) {
  if (bytes < 1024) return bytes === 1 ? "1 byte" : `${bytes} bytes`;
  const units = ["KB", "MB", "GB"];
  const step = Math.min(Math.floor(Math.log2(bytes) / 10), units.length);
  return `${Number((bytes / 1024 ** step).toFixed(1))} ${units[step - 1]}`;
}

/** Sends a file straight to the storage. XMLHttpRequest, because fetch reports no upload progress. */
export function put(
  { url, headers }: { url: string; headers: Record<string, string> },
  file: File,
  onProgress: (percent: number) => void,
  signal: AbortSignal,
) {
  return new Promise<void>((resolve, reject) => {
    const sending = new XMLHttpRequest();
    const failed = (message: string) => reject(new ApiError(sending.status, message));
    sending.open("PUT", url);
    for (const [name, value] of Object.entries(headers)) sending.setRequestHeader(name, value);
    sending.upload.onprogress = ({ loaded, total }) => onProgress(total ? Math.round((loaded / total) * 100) : 100);
    sending.onload = () =>
      sending.status >= 200 && sending.status < 300 ? resolve() : failed("The storage refused the upload. Try again.");
    sending.onerror = () => failed("Could not reach the storage. Check your connection and try again.");
    sending.onabort = () => failed("Upload cancelled.");
    signal.addEventListener("abort", () => sending.abort());
    sending.send(file);
  });
}
