import * as React from "react";
import {
  AlertTriangle,
  ArrowDown,
  ArrowUp,
  Camera,
  CheckCircle2,
  Crop,
  FileSearch,
  ImagePlus,
  RotateCw,
  ScanLine,
  Trash2,
  VideoOff,
} from "lucide-react";

import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { useAnalysis } from "@/context/AnalysisContext";
import { useNotifications } from "@/context/NotificationContext";
import {
  extractApiError,
  ingestScannedDocument,
  previewScannedPages,
  type ScanPreviewPage,
} from "@/lib/api";
import type { UploadAnalysisResponse } from "@/types/cerberus";

interface ScannedPageItem {
  id: string;
  file: File;
  previewUrl: string;
  rotation: number;
  cropped: boolean;
}

interface ScanDocumentPanelProps {
  onIngestComplete: (res: UploadAnalysisResponse) => void;
}

async function renderTransformedFile(item: ScannedPageItem): Promise<File> {
  if (item.rotation === 0 && !item.cropped) {
    return item.file;
  }
  const img = new Image();
  img.src = item.previewUrl;
  await new Promise<void>((resolve, reject) => {
    img.onload = () => resolve();
    img.onerror = () => reject(new Error(`Failed to load ${item.file.name}`));
  });

  const rad = (item.rotation * Math.PI) / 180;
  const swap = item.rotation % 180 !== 0;
  const cropMargin = item.cropped ? 0.06 : 0;
  const sx = Math.round(img.width * cropMargin);
  const sy = Math.round(img.height * cropMargin);
  const sw = Math.max(1, Math.round(img.width * (1 - 2 * cropMargin)));
  const sh = Math.max(1, Math.round(img.height * (1 - 2 * cropMargin)));

  const canvas = document.createElement("canvas");
  canvas.width = swap ? sh : sw;
  canvas.height = swap ? sw : sh;
  const ctx = canvas.getContext("2d");
  if (!ctx) return item.file;

  ctx.translate(canvas.width / 2, canvas.height / 2);
  ctx.rotate(rad);
  ctx.drawImage(img, sx, sy, sw, sh, -sw / 2, -sh / 2, sw, sh);

  const blob = await new Promise<Blob | null>((resolve) =>
    canvas.toBlob(resolve, "image/png", 0.95)
  );
  if (!blob) return item.file;
  return new File([blob], item.file.name.replace(/\.[^.]+$/, ".png"), { type: "image/png" });
}

export function ScanDocumentPanel({ onIngestComplete }: ScanDocumentPanelProps) {
  const { selectAnalysis } = useAnalysis();
  const { notify } = useNotifications();

  const [pages, setPages] = React.useState<ScannedPageItem[]>([]);
  const [selectedIdx, setSelectedIdx] = React.useState<number>(0);
  const [docName, setDocName] = React.useState("scanned_evidence.pdf");
  const [cameraActive, setCameraActive] = React.useState(false);
  const [cameraError, setCameraError] = React.useState<string | null>(null);
  const [ocrLoading, setOcrLoading] = React.useState(false);
  const [ocrResults, setOcrResults] = React.useState<ScanPreviewPage[] | null>(null);
  const [ocrStatusMsg, setOcrStatusMsg] = React.useState<string | null>(null);
  const [ingesting, setIngesting] = React.useState(false);
  const [progress, setProgress] = React.useState(0);
  const [error, setError] = React.useState<string | null>(null);

  const videoRef = React.useRef<HTMLVideoElement>(null);
  const streamRef = React.useRef<MediaStream | null>(null);
  const photoInputRef = React.useRef<HTMLInputElement>(null);

  const stopCamera = React.useCallback(() => {
    if (streamRef.current) {
      streamRef.current.getTracks().forEach((t) => t.stop());
      streamRef.current = null;
    }
    setCameraActive(false);
  }, []);

  React.useEffect(() => {
    return () => {
      stopCamera();
    };
  }, [stopCamera]);

  const startCamera = async () => {
    setCameraError(null);
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      setCameraError("Browser camera API is unavailable in this environment. You can still upload document photos below.");
      return;
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        video: { facingMode: "environment" },
      });
      streamRef.current = stream;
      setCameraActive(true);
      requestAnimationFrame(() => {
        if (videoRef.current) {
          videoRef.current.srcObject = stream;
        }
      });
    } catch (err) {
      setCameraError(
        err instanceof Error
          ? `Camera permission or hardware unavailable: ${err.message}`
          : "Could not access camera."
      );
    }
  };

  const captureFromCamera = () => {
    const video = videoRef.current;
    if (!video || !video.videoWidth) return;
    const canvas = document.createElement("canvas");
    canvas.width = video.videoWidth;
    canvas.height = video.videoHeight;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.drawImage(video, 0, 0);
    canvas.toBlob((blob) => {
      if (!blob) return;
      const file = new File([blob], `scan_page_${pages.length + 1}.png`, { type: "image/png" });
      const url = URL.createObjectURL(blob);
      setPages((prev) => [...prev, { id: crypto.randomUUID(), file, previewUrl: url, rotation: 0, cropped: false }]);
      setSelectedIdx(pages.length);
      setOcrResults(null);
    }, "image/png");
  };

  const handlePhotoUpload = (incoming: FileList | null) => {
    if (!incoming) return;
    const added: ScannedPageItem[] = Array.from(incoming).map((file) => ({
      id: crypto.randomUUID(),
      file,
      previewUrl: URL.createObjectURL(file),
      rotation: 0,
      cropped: false,
    }));
    setPages((prev) => {
      const next = [...prev, ...added];
      setSelectedIdx(prev.length);
      return next;
    });
    setOcrResults(null);
    setError(null);
  };

  const rotatePage = (idx: number) => {
    setPages((prev) =>
      prev.map((p, i) => (i === idx ? { ...p, rotation: (p.rotation + 90) % 360 } : p))
    );
    setOcrResults(null);
  };

  const toggleCropPage = (idx: number) => {
    setPages((prev) =>
      prev.map((p, i) => (i === idx ? { ...p, cropped: !p.cropped } : p))
    );
    setOcrResults(null);
  };

  const movePage = (idx: number, dir: -1 | 1) => {
    const target = idx + dir;
    if (target < 0 || target >= pages.length) return;
    setPages((prev) => {
      const copy = [...prev];
      const [item] = copy.splice(idx, 1);
      copy.splice(target, 0, item);
      return copy;
    });
    setSelectedIdx(target);
    setOcrResults(null);
  };

  const removePage = (idx: number) => {
    setPages((prev) => {
      const copy = prev.filter((_, i) => i !== idx);
      setSelectedIdx((cur) => Math.max(0, Math.min(cur, copy.length - 1)));
      return copy;
    });
    setOcrResults(null);
  };

  const handleOcrPreview = async () => {
    if (pages.length === 0 || ocrLoading) return;
    setOcrLoading(true);
    setError(null);
    setOcrStatusMsg("Running Tesseract OCR on scanned pages...");
    try {
      const transformed = await Promise.all(pages.map(renderTransformedFile));
      const res = await previewScannedPages(transformed);
      setOcrResults(res.pages);
      setOcrStatusMsg(
        res.ocr_available
          ? `OCR completed (${res.ocr_message})`
          : `OCR unavailable: ${res.ocr_message}`
      );
    } catch (err) {
      const msg = extractApiError(err);
      setError(msg);
      setOcrStatusMsg(null);
    } finally {
      setOcrLoading(false);
    }
  };

  const handleIngest = async () => {
    if (pages.length === 0 || ingesting) return;
    setIngesting(true);
    setProgress(0);
    setError(null);
    try {
      const transformed = await Promise.all(pages.map(renderTransformedFile));
      const res = await ingestScannedDocument(transformed, docName, setProgress);
      const ok = await selectAnalysis(res.analysis_id);
      if (!ok) {
        throw new Error("Scanned PDF ingested, but analysis details could not be retrieved.");
      }
      notify(
        "success",
        "Scanned document ingested",
        `${res.counts.documents} searchable PDF · ${res.counts.claims} claim(s) · ${res.counts.conflicts} conflict(s)`
      );
      onIngestComplete(res);
      setPages([]);
      setOcrResults(null);
      setProgress(100);
    } catch (err) {
      const msg = extractApiError(err);
      setError(msg);
      notify("error", "Scan ingestion failed", msg);
    } finally {
      setIngesting(false);
    }
  };

  const activePage = pages[selectedIdx];
  const activeOcr = ocrResults?.[selectedIdx];

  return (
    <div className="space-y-6">
      {error && (
        <Alert variant="destructive">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
          <div>
            <div className="font-semibold">Scan Error</div>
            <div className="mt-0.5 text-xs opacity-90">{error}</div>
          </div>
        </Alert>
      )}

      {cameraError && (
        <Alert>
          <VideoOff className="mt-0.5 h-4 w-4 shrink-0 text-amber-400" />
          <div className="text-xs">{cameraError}</div>
        </Alert>
      )}

      <div className="grid gap-6 lg:grid-cols-2">
        {/* Left: Capture & Photo Upload */}
        <Card>
          <CardHeader>
            <CardTitle className="flex items-center gap-2 text-base">
              <ScanLine className="h-4 w-4 text-[#C87620]" />
              Capture or Upload Scanned Pages
            </CardTitle>
            <CardDescription>
              Use your device camera or upload photographs of physical documents.
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-4">
            <div className="flex flex-wrap gap-2">
              {!cameraActive ? (
                <Button type="button" variant="outline" onClick={() => void startCamera()}>
                  <Camera className="h-4 w-4 text-[#C87620]" />
                  Start Camera
                </Button>
              ) : (
                <>
                  <Button type="button" onClick={captureFromCamera}>
                    <Camera className="h-4 w-4" />
                    Capture Page
                  </Button>
                  <Button type="button" variant="outline" onClick={stopCamera}>
                    <VideoOff className="h-4 w-4" />
                    Stop Camera
                  </Button>
                </>
              )}

              <Button
                type="button"
                variant="outline"
                onClick={() => photoInputRef.current?.click()}
              >
                <ImagePlus className="h-4 w-4 text-[#C87620]" />
                Upload Document Photos
              </Button>
              <input
                ref={photoInputRef}
                type="file"
                accept="image/*"
                multiple
                className="hidden"
                onChange={(e) => handlePhotoUpload(e.target.files)}
              />
            </div>

            {cameraActive && (
              <div className="overflow-hidden rounded-lg border border-border bg-black">
                <video
                  ref={videoRef}
                  autoPlay
                  playsInline
                  muted
                  className="max-h-72 w-full object-contain"
                />
              </div>
            )}

            {/* Page list */}
            <div className="space-y-2">
              <div className="flex items-center justify-between text-xs text-muted-foreground">
                <span>Scanned Pages</span>
                <Badge variant="neutral">{pages.length} page(s)</Badge>
              </div>
              {pages.length === 0 ? (
                <div className="rounded-lg border border-dashed border-border p-6 text-center text-xs text-muted-foreground">
                  No pages captured yet. Start the camera or upload document photos.
                </div>
              ) : (
                <div className="max-h-64 space-y-2 overflow-y-auto pr-1">
                  {pages.map((p, idx) => (
                    <div
                      key={p.id}
                      onClick={() => setSelectedIdx(idx)}
                      className={`flex cursor-pointer items-center justify-between rounded-md border px-3 py-2 text-xs transition ${
                        idx === selectedIdx
                          ? "border-[#C87620] bg-[#C87620]/10"
                          : "border-border hover:bg-muted/40"
                      }`}
                    >
                      <div className="flex items-center gap-2 truncate">
                        <Badge variant="neutral">P{idx + 1}</Badge>
                        <span className="truncate font-medium">{p.file.name}</span>
                        {p.rotation !== 0 && (
                          <span className="text-[10px] text-muted-foreground">{p.rotation}°</span>
                        )}
                        {p.cropped && (
                          <span className="text-[10px] text-amber-400">Cropped</span>
                        )}
                      </div>
                      <div className="flex items-center gap-1" onClick={(e) => e.stopPropagation()}>
                        <Button size="icon" variant="ghost" className="h-7 w-7" onClick={() => rotatePage(idx)} title="Rotate 90°">
                          <RotateCw className="h-3.5 w-3.5" />
                        </Button>
                        <Button size="icon" variant="ghost" className="h-7 w-7" onClick={() => toggleCropPage(idx)} title="Toggle margin crop">
                          <Crop className="h-3.5 w-3.5" />
                        </Button>
                        <Button size="icon" variant="ghost" className="h-7 w-7" onClick={() => movePage(idx, -1)} disabled={idx === 0} title="Move up">
                          <ArrowUp className="h-3.5 w-3.5" />
                        </Button>
                        <Button size="icon" variant="ghost" className="h-7 w-7" onClick={() => movePage(idx, 1)} disabled={idx === pages.length - 1} title="Move down">
                          <ArrowDown className="h-3.5 w-3.5" />
                        </Button>
                        <Button size="icon" variant="ghost" className="h-7 w-7 text-destructive" onClick={() => removePage(idx)} title="Delete page">
                          <Trash2 className="h-3.5 w-3.5" />
                        </Button>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </CardContent>
        </Card>

        {/* Right: Preview & OCR */}
        <Card>
          <CardHeader>
            <CardTitle className="flex items-center gap-2 text-base">
              <FileSearch className="h-4 w-4 text-[#C87620]" />
              Page Preview & OCR Inspection
            </CardTitle>
            <CardDescription>
              Inspect scanned pages alongside OCR-extracted text before ingesting.
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-4">
            {activePage ? (
              <div className="flex max-h-64 items-center justify-center overflow-hidden rounded-lg border border-border bg-muted/20 p-2">
                <img
                  src={activePage.previewUrl}
                  alt={`Page ${selectedIdx + 1}`}
                  style={{
                    transform: `rotate(${activePage.rotation}deg) scale(${activePage.cropped ? 1.08 : 1})`,
                  }}
                  className="max-h-56 object-contain transition-transform"
                />
              </div>
            ) : (
              <div className="rounded-lg border border-dashed border-border p-10 text-center text-xs text-muted-foreground">
                Select or capture a page to preview.
              </div>
            )}

            <div className="flex flex-wrap items-center gap-2">
              <Button
                type="button"
                variant="outline"
                disabled={pages.length === 0 || ocrLoading}
                onClick={() => void handleOcrPreview()}
              >
                <FileSearch className="h-4 w-4 text-[#C87620]" />
                {ocrLoading ? "Running OCR..." : "Preview OCR Text"}
              </Button>
              {ocrStatusMsg && (
                <span className="text-xs text-muted-foreground">{ocrStatusMsg}</span>
              )}
            </div>

            {activeOcr && (
              <div className="space-y-2 rounded-lg border border-border bg-muted/20 p-3">
                <div className="flex items-center justify-between">
                  <span className="text-xs font-semibold">
                    Page {activeOcr.page} Extracted Text
                  </span>
                  {activeOcr.confidence !== null && (
                    <Badge variant={activeOcr.low_confidence ? "danger" : "success"}>
                      {activeOcr.low_confidence ? "Low Confidence: " : "Confidence: "}
                      {activeOcr.confidence}%
                    </Badge>
                  )}
                </div>
                {activeOcr.warning && (
                  <div className="text-xs text-amber-400">{activeOcr.warning}</div>
                )}
                <pre className="max-h-36 overflow-y-auto whitespace-pre-wrap text-xs text-foreground/90">
                  {activeOcr.text || "(No text detected)"}
                </pre>
              </div>
            )}

            <div className="space-y-2 border-t border-border pt-4">
              <label className="block text-xs font-medium text-muted-foreground">
                Output Searchable PDF Name
              </label>
              <input
                type="text"
                value={docName}
                onChange={(e) => setDocName(e.target.value)}
                className="w-full rounded-md border border-border bg-background px-3 py-1.5 text-sm"
                placeholder="scanned_evidence.pdf"
              />
              {ingesting && (
                <div className="h-2 w-full overflow-hidden rounded-full bg-muted">
                  <div
                    className="h-full bg-[#C87620] transition-all"
                    style={{ width: `${progress}%` }}
                  />
                </div>
              )}
              <Button
                type="button"
                className="w-full"
                disabled={pages.length === 0 || ingesting}
                onClick={() => void handleIngest()}
              >
                <CheckCircle2 className="h-4 w-4" />
                {ingesting
                  ? `Building Searchable PDF & Ingesting (${progress}%)...`
                  : "Save Searchable PDF & Ingest"}
              </Button>
            </div>
          </CardContent>
        </Card>
      </div>
    </div>
  );
}
