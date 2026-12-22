// Browser-side settings, fixed when the application is built.
export const config = {
  // How often the library is refreshed while documents are being processed.
  libraryRefreshMs: Number(process.env.NEXT_PUBLIC_LIBRARY_REFRESH_MS ?? 3000),
  documentsPerPage: Number(process.env.NEXT_PUBLIC_DOCUMENTS_PER_PAGE ?? 50),
  conversationsPerPage: Number(process.env.NEXT_PUBLIC_CONVERSATIONS_PER_PAGE ?? 50),
}
