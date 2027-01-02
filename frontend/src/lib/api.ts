import axios from "axios";

import type {
  AnalysisDetailResponse,
  AnalysisListResponse,
  AskResponse,
  BriefResponse,
  ConflictType,
  ConflictsResponse,
  DeleteAnalysisResponse,
  DigitalTwinResponse,
  ForensicsResponse,
  GraphResponse,
  HealthResponse,
  Severity,
  UploadAnalysisResponse,
} from "@/types/cerberus";

export const API_BASE_URL =
  import.meta.env.VITE_API_BASE_URL || "http://127.0.0.1:8000";

export const apiClient = axios.create({
  baseURL: API_BASE_URL,
  timeout: 300_000,
});

export function extractApiError(error: unknown): string {
  if (axios.isAxiosError(error)) {
    const detail = (error.response?.data as { detail?: string } | undefined)?.detail;
    if (detail) return detail;
    if (error.code === "ERR_NETWORK") {
      return `Cannot reach local CERBERUS-X backend at ${API_BASE_URL}. Ensure FastAPI is running on localhost:8000.`;
    }
    return error.message || "Request failed";
  }
  if (error instanceof Error) return error.message;
  return "Unexpected error";
}

export async function fetchHealth(): Promise<HealthResponse> {
  const { data } = await apiClient.get<HealthResponse>("/api/health");
  return data;
}

export interface UploadJobResponse {
  job_id: string;
  status: string;
  progress: number;
  stage_message: string;
  result?: UploadAnalysisResponse | null;
  error?: string | null;
}

export async function uploadEvidenceFiles(
  files: File[],
  onProgress?: (percent: number) => void,
  onStage?: (stage: string) => void
): Promise<UploadAnalysisResponse> {
  const form = new FormData();
  for (const file of files) {
    form.append("files", file);
  }
  onStage?.("Uploading files to server...");
  const { data: job } = await apiClient.post<UploadJobResponse>("/api/upload/async", form, {
    headers: { "Content-Type": "multipart/form-data" },
    onUploadProgress: (evt) => {
      if (onProgress && evt.total) {
        onProgress(Math.round((evt.loaded * 30) / evt.total));
      }
    },
  });

  onProgress?.(job.progress);
  onStage?.(job.stage_message);

  // Poll for background ingestion completion
  for (;;) {
    await new Promise((resolve) => setTimeout(resolve, 1500));
    const { data: status } = await apiClient.get<UploadJobResponse>(
      `/api/upload/status/${job.job_id}`
    );
    onProgress?.(status.progress);
    onStage?.(status.stage_message);
    if (status.status === "completed" && status.result) {
      return status.result;
    }
    if (status.status === "failed") {
      throw new Error(status.error || "Ingestion failed.");
    }
  }
}

export interface ScanPreviewPage {
  page: number;
  filename: string;
  text: string;
  confidence: number | null;
  low_confidence: boolean;
  warning: string | null;
}

export interface ScanPreviewResponse {
  ocr_available: boolean;
  ocr_message: string;
  pages: ScanPreviewPage[];
  combined_text: string;
}

export async function previewScannedPages(files: File[]): Promise<ScanPreviewResponse> {
  const form = new FormData();
  for (const file of files) {
    form.append("files", file);
  }
  const { data } = await apiClient.post<ScanPreviewResponse>("/api/scan/preview", form, {
    headers: { "Content-Type": "multipart/form-data" },
  });
  return data;
}

export async function ingestScannedDocument(
  files: File[],
  documentName: string,
  onProgress?: (percent: number) => void
): Promise<UploadAnalysisResponse> {
  const form = new FormData();
  for (const file of files) {
    form.append("files", file);
  }
  form.append("document_name", documentName || "scanned_document.pdf");
  const { data } = await apiClient.post<UploadAnalysisResponse>("/api/scan/ingest", form, {
    headers: { "Content-Type": "multipart/form-data" },
    onUploadProgress: (evt) => {
      if (onProgress && evt.total) {
        onProgress(Math.round((evt.loaded * 100) / evt.total));
      }
    },
  });
  return data;
}

export async function runDemoAnalysis(): Promise<UploadAnalysisResponse> {
  const { data } = await apiClient.post<UploadAnalysisResponse>("/api/demo");
  return data;
}

export async function fetchAnalyses(): Promise<AnalysisListResponse> {
  const { data } = await apiClient.get<AnalysisListResponse>("/api/analyses");
  return data;
}

export async function fetchAnalysis(analysisId: string): Promise<AnalysisDetailResponse> {
  const { data } = await apiClient.get<AnalysisDetailResponse>(
    `/api/analysis/${encodeURIComponent(analysisId)}`
  );
  return data;
}

export async function deleteAnalysis(analysisId: string): Promise<DeleteAnalysisResponse> {
  const { data } = await apiClient.delete<DeleteAnalysisResponse>(
    `/api/analysis/${encodeURIComponent(analysisId)}`
  );
  return data;
}

export async function fetchGraph(analysisId: string): Promise<GraphResponse> {
  const { data } = await apiClient.get<GraphResponse>(
    `/api/analysis/${encodeURIComponent(analysisId)}/graph`
  );
  return data;
}

export async function fetchConflicts(
  analysisId: string,
  filters?: {
    conflict_type?: ConflictType;
    severity?: Severity;
    only_real_problems?: boolean;
  }
): Promise<ConflictsResponse> {
  const { data } = await apiClient.get<ConflictsResponse>(
    `/api/analysis/${encodeURIComponent(analysisId)}/conflicts`,
    { params: filters }
  );
  return data;
}

export async function fetchDigitalTwin(
  analysisId: string,
  entityId?: string
): Promise<DigitalTwinResponse> {
  const { data } = await apiClient.get<DigitalTwinResponse>(
    `/api/analysis/${encodeURIComponent(analysisId)}/digital-twin`,
    { params: entityId ? { entity_id: entityId } : undefined }
  );
  return data;
}

export async function askAnalysisQuestion(
  analysisId: string,
  question: string,
  useLlm = false
): Promise<AskResponse> {
  const { data } = await apiClient.post<AskResponse>(
    `/api/analysis/${encodeURIComponent(analysisId)}/ask`,
    { question, use_llm: useLlm }
  );
  return data;
}

export async function generateAnalysisBrief(analysisId: string): Promise<BriefResponse> {
  const { data } = await apiClient.post<BriefResponse>(
    `/api/analysis/${encodeURIComponent(analysisId)}/brief`
  );
  return data;
}

export async function fetchForensics(analysisId: string): Promise<ForensicsResponse> {
  const { data } = await apiClient.get<ForensicsResponse>(
    `/api/analysis/${encodeURIComponent(analysisId)}/forensics`
  );
  return data;
}
