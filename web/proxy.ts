import { NextResponse, type NextRequest } from "next/server"

// Only a quick check that a session cookie exists; the layout checks the session itself.
export function proxy(request: NextRequest) {
  const cookie = process.env.SESSION_COOKIE ?? "docchat_session"
  if (request.cookies.has(cookie)) return NextResponse.next()
  const signIn = request.nextUrl.clone()
  signIn.pathname = "/session/sign-in"
  signIn.search = `?next=${encodeURIComponent(request.nextUrl.pathname + request.nextUrl.search)}`
  return NextResponse.redirect(signIn)
}

export const config = {
  // Pages only: the API pass-through, sign-in routes and assets check for themselves.
  matcher: ["/((?!api/|session/|health|_next/|favicon.ico).*)"],
}
