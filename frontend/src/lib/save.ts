/* Saving exports where people want them.

   The desktop window can't download files the way a browser does (that is what produced "no permission
   to write" errors), so every export — a single table's CSV or Excel, or the whole report — goes through
   saveBlob():
     · "Ask every time" (default): the desktop window's own Save-as dialog, or the browser's Save-as
       picker where it has one; otherwise a normal browser download.
     · "Always save to a folder": the local server writes the file straight into the chosen folder.
   If a dialog can't open or the place picked can't be written to, it falls back to the export folder
   (Downloads unless changed) and says exactly where the file went. */
import { getJSON, sendJSON } from "./api";

export type Notify = (msg: string, kind?: string, ms?: number) => void;
export type ExportSettings = { mode: "ask" | "folder"; folder: string; default_folder: string };
type Saved = { saved?: boolean; path?: string; folder?: string; filename?: string; cancelled?: boolean; error?: string };

declare global {
  interface Window {
    pywebview?: { api?: { save_file?: (n: string, b64: string, folder: string) => Promise<Saved>;
      choose_folder?: (start: string) => Promise<{ folder?: string; cancelled?: boolean; error?: string }> } };
    showSaveFilePicker?: (o: any) => Promise<any>;
  }
}

let settings: ExportSettings | null = null;
let lastFolder = "";
export async function exportSettings(fresh = false): Promise<ExportSettings> {
  if (!settings || fresh) settings = await getJSON<ExportSettings>("/api/export-settings");
  return settings;
}
export async function setExportSettings(s: { mode: string; folder?: string }): Promise<ExportSettings> {
  settings = await sendJSON<ExportSettings>("/api/export-settings", "PUT", s);
  return settings;
}
export const isDesktop = () => !!(window.pywebview && window.pywebview.api && window.pywebview.api.save_file);
export async function chooseFolder(start = ""): Promise<string | null> {
  const fn = window.pywebview?.api?.choose_folder;
  if (!fn) return null;
  const r = await fn(start);
  return r && r.folder ? r.folder : null;
}

function toB64(blob: Blob): Promise<string> {
  return new Promise((res, rej) => {
    const fr = new FileReader();
    fr.onload = () => res(String(fr.result).replace(/^data:[^,]*,/, ""));
    fr.onerror = () => rej(fr.error);
    fr.readAsDataURL(blob);
  });
}

async function serverSave(filename: string, blob: Blob, folder?: string): Promise<Saved> {
  return sendJSON<Saved>("/api/files/save", "POST", { filename, data_b64: await toB64(blob), folder: folder || null });
}

const TYPES: Record<string, [string, string]> = {
  csv: ["CSV file", "text/csv"], xlsx: ["Excel workbook", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"],
  html: ["Web page", "text/html"], pdf: ["PDF", "application/pdf"],
};

export async function saveBlob(filename: string, blob: Blob, notify: Notify): Promise<boolean> {
  const done = (r: Saved) => { if (r.folder) lastFolder = r.folder; notify(`Saved ${r.filename} to ${r.folder}`, "good", 9000); return true; };
  let s: ExportSettings;
  try { s = await exportSettings(); } catch { s = { mode: "ask", folder: "", default_folder: "" }; }
  try {
    if (s.mode === "folder") return done(await serverSave(filename, blob, s.folder));
    // 1 · the desktop window's own Save-as dialog
    if (isDesktop()) {
      const r = await window.pywebview!.api!.save_file!(filename, await toB64(blob), lastFolder || s.folder || "");
      if (r.cancelled) return false;
      if (!r.error) return done(r);
      notify(`${r.error} Saving to your export folder instead.`, "", 6000);
      return done(await serverSave(filename, blob));
    }
    // 2 · the browser's Save-as picker (Chrome / Edge)
    if (window.showSaveFilePicker) {
      const ext = filename.split(".").pop()!.toLowerCase();
      const [desc, mime] = TYPES[ext] || ["File", blob.type || "application/octet-stream"];
      try {
        const h = await window.showSaveFilePicker({ suggestedName: filename, types: [{ description: desc, accept: { [mime]: [`.${ext}`] } }] });
        const w = await h.createWritable();
        await w.write(blob);
        await w.close();
        notify(`Saved ${h.name}`, "good", 7000);
        return true;
      } catch (err) {
        if ((err as Error).name === "AbortError") return false;
        // blocked by policy or not allowed here — fall through to a normal download
      }
    }
    // 3 · a normal browser download
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url; a.download = filename; document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 30000);
    notify(`Downloading ${filename}`, "good", 5000);
    return true;
  } catch (err) {
    notify(`Couldn't save ${filename}: ${(err as Error).message}`, "bad", 9000);
    return false;
  }
}

/* fetch a file from the local server (a report export, or a table rendered to Excel) as a Blob */
export async function fetchBlob(path: string, body?: unknown): Promise<{ blob: Blob; name: string | null }> {
  const res = await fetch(path, body === undefined ? {} : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  if (!res.ok) {
    const j = await res.json().catch(() => ({}));
    throw new Error((j && j.detail) || res.statusText);
  }
  const m = /filename="?([^";]+)"?/.exec(res.headers.get("content-disposition") || "");
  return { blob: await res.blob(), name: m ? m[1] : null };
}

export const fileSafe = (s: string) => (s || "table").replace(/[<>:"/\\|?*\x00-\x1f]+/g, " ").replace(/\s+/g, " ").trim().slice(0, 90) || "table";
