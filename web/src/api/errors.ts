/** The API's error shape: {"error": {"code", "message", "request_id"}} (app/api/errors.py). */
export class ApiError extends Error {
  readonly status: number
  readonly code: string
  readonly requestId: string | null

  constructor(status: number, code: string, message: string, requestId: string | null) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.code = code
    this.requestId = requestId
  }

  static from(status: number, body: unknown): ApiError {
    const error = (body as { error?: { code?: string; message?: string; request_id?: string } })
      ?.error
    if (error?.message) {
      return new ApiError(status, error.code ?? 'error', error.message, error.request_id ?? null)
    }
    const detail = (body as { detail?: unknown })?.detail
    if (Array.isArray(detail)) {
      // FastAPI request validation (422): field-level messages
      const message = detail
        .map((d: { loc?: unknown[]; msg?: string }) => `${(d.loc ?? []).slice(1).join('.')}: ${d.msg}`)
        .join('; ')
      return new ApiError(status, 'invalid_request', message, null)
    }
    return new ApiError(status, 'error', `Request failed (${status})`, null)
  }
}

export function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : 'Something went wrong'
}
