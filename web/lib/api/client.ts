import type { ErrorDetail } from "@/lib/api/types"

export const API_BASE = "/api"

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly detail: ErrorDetail
  ) {
    super(detail.message)
  }
}

export function errorDetail(status: number, body: unknown): ErrorDetail {
  const detail = (body as { detail?: unknown } | null)?.detail
  if (detail && typeof detail === "object" && "code" in detail && "message" in detail) {
    return detail as ErrorDetail
  }
  if (status === 422) {
    return { code: "invalid_request", message: "The request was not accepted." }
  }
  if (status === 413) {
    return { code: "file_too_large", message: "The file is larger than the upload limit." }
  }
  return { code: "unexpected", message: `The request failed (HTTP ${status}).` }
}

/** Sends the browser to sign in again when the session has ended, then back to this page. */
export function signInAgainIfSignedOut(error: ApiError): void {
  if (error.status === 401 && error.detail.code === "signed_out") {
    const next = window.location.pathname + window.location.search
    // Sign-in is a server route that leaves the application, so this must be a full navigation.
    // eslint-disable-next-line @next/next/no-location-assign-relative-destination
    window.location.assign(`/session/sign-in?next=${encodeURIComponent(next)}`)
  }
}

export async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_BASE}${path}`, init)
  if (!response.ok) {
    const body: unknown = await response.json().catch(() => null)
    const error = new ApiError(response.status, errorDetail(response.status, body))
    signInAgainIfSignedOut(error)
    throw error
  }
  if (response.status === 204) return undefined as T
  return (await response.json()) as T
}

export function json(method: string, body: unknown): RequestInit {
  return {
    method,
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
  }
}
