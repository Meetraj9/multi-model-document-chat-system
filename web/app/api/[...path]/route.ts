import type { NextRequest } from "next/server"

import { getAccessToken } from "@/lib/server/session"
import { getSettings } from "@/lib/server/settings"

// Headers passed on to the API and back to the browser. Everything else, cookies included, stays.
const REQUEST_HEADERS = [
  "accept",
  "content-type",
  "content-length",
  "last-event-id",
]
const RESPONSE_HEADERS = ["content-type", "content-length", "www-authenticate"]

function pick(headers: Headers, names: string[]): Headers {
  const picked = new Headers()
  for (const name of names) {
    const value = headers.get(name)
    if (value !== null) picked.set(name, value)
  }
  return picked
}

function signedOut(): Response {
  return Response.json(
    {
      detail: {
        code: "signed_out",
        message: "Your sign-in has ended. Sign in again.",
      },
    },
    { status: 401 }
  )
}

async function forward(
  request: NextRequest,
  context: { params: Promise<{ path: string[] }> }
) {
  const token = await getAccessToken()
  if (!token) return signedOut()
  const { path } = await context.params
  const target = new URL(
    path.map(encodeURIComponent).join("/"),
    `${getSettings().API_URL}/`
  )
  target.search = request.nextUrl.search
  const headers = pick(request.headers, REQUEST_HEADERS)
  headers.set("authorization", `Bearer ${token}`)
  const hasBody = request.method !== "GET" && request.method !== "HEAD"
  let response: Response
  try {
    response = await fetch(target, {
      method: request.method,
      headers,
      // Uploads stream through without being held in memory.
      body: hasBody ? request.body : undefined,
      duplex: hasBody ? "half" : undefined,
      signal: request.signal,
      cache: "no-store",
      redirect: "manual",
    } as RequestInit)
  } catch (error) {
    if (request.signal.aborted) throw error
    console.error("The API could not be reached", error)
    return Response.json(
      {
        detail: {
          code: "api_unavailable",
          message: "The service cannot be reached. Try again shortly.",
        },
      },
      { status: 503 }
    )
  }
  const passed = pick(response.headers, RESPONSE_HEADERS)
  passed.set("cache-control", "no-store")
  return new Response(response.body, {
    status: response.status,
    headers: passed,
  })
}

export const GET = forward
export const POST = forward
export const DELETE = forward
