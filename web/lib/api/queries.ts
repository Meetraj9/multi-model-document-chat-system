"use client"

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"

import { ApiError, errorDetail, json, request, signInAgainIfSignedOut } from "@/lib/api/client"
import type {
  Conversation,
  ConversationList,
  Detail,
  Document,
  DocumentList,
  DocumentStatus,
  DocumentUsage,
  Issue,
  Message,
  Page,
  PageContent,
  RegionOffer,
  RegionRef,
  Table,
  TableContent,
} from "@/lib/api/types"
import { config } from "@/lib/config"

export const FINAL_STATUSES: readonly DocumentStatus[] = [
  "completed",
  "completed_with_issues",
  "failed",
]

export const keys = {
  documents: ["documents"] as const,
  document: (id: string) => ["documents", id] as const,
  pages: (id: string) => ["documents", id, "pages"] as const,
  page: (id: string, number: number) => ["documents", id, "pages", number] as const,
  tables: (id: string) => ["documents", id, "tables"] as const,
  table: (id: string, tableId: string) => ["documents", id, "tables", tableId] as const,
  details: (id: string) => ["documents", id, "details"] as const,
  issues: (id: string) => ["documents", id, "issues"] as const,
  regions: (id: string) => ["documents", id, "regions"] as const,
  usage: (id: string) => ["documents", id, "usage"] as const,
  conversations: ["conversations"] as const,
  messages: (id: string) => ["conversations", id, "messages"] as const,
}

export function useDocuments() {
  return useQuery({
    queryKey: keys.documents,
    queryFn: () => request<DocumentList>(`/documents?limit=${config.documentsPerPage}`),
    refetchInterval: (query) =>
      query.state.data?.items.some((document) => !FINAL_STATUSES.includes(document.status))
        ? config.libraryRefreshMs
        : false,
  })
}

export function useDocument(id: string) {
  return useQuery({
    queryKey: keys.document(id),
    queryFn: () => request<Document>(`/documents/${id}`),
  })
}

export function usePages(id: string) {
  return useQuery({ queryKey: keys.pages(id), queryFn: () => request<Page[]>(`/documents/${id}/pages`) })
}

export function usePageContent(id: string, number: number, enabled: boolean) {
  return useQuery({
    queryKey: keys.page(id, number),
    queryFn: () => request<PageContent>(`/documents/${id}/pages/${number}`),
    enabled,
  })
}

export function useTables(id: string) {
  return useQuery({ queryKey: keys.tables(id), queryFn: () => request<Table[]>(`/documents/${id}/tables`) })
}

export function useTable(id: string, tableId: string | null) {
  return useQuery({
    queryKey: keys.table(id, tableId ?? ""),
    queryFn: () => request<TableContent>(`/documents/${id}/tables/${tableId}`),
    enabled: tableId !== null,
  })
}

export function useDetails(id: string) {
  return useQuery({ queryKey: keys.details(id), queryFn: () => request<Detail[]>(`/documents/${id}/details`) })
}

export function useIssues(id: string) {
  return useQuery({ queryKey: keys.issues(id), queryFn: () => request<Issue[]>(`/documents/${id}/issues`) })
}

export function useRegionOffer(id: string) {
  return useQuery({ queryKey: keys.regions(id), queryFn: () => request<RegionOffer>(`/documents/${id}/regions`) })
}

export function useDocumentUsage(id: string) {
  return useQuery({ queryKey: keys.usage(id), queryFn: () => request<DocumentUsage>(`/documents/${id}/usage`) })
}

/** All regions on offer when `regions` is left out. */
export function useReadRegions(id: string) {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (regions?: RegionRef[]) =>
      request<Document>(`/documents/${id}/regions`, json("POST", regions ? { regions } : {})),
    onSuccess: (document) => {
      client.setQueryData(keys.document(document.id), document)
      void client.invalidateQueries({ queryKey: keys.regions(document.id) })
      void client.invalidateQueries({ queryKey: keys.documents, exact: true })
    },
  })
}

export function useRetryDocument() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (id: string) => request<Document>(`/documents/${id}/retry`, { method: "POST" }),
    onSuccess: (document) => {
      client.setQueryData(keys.document(document.id), document)
      void client.invalidateQueries({ queryKey: keys.document(document.id) })
      void client.invalidateQueries({ queryKey: keys.documents, exact: true })
    },
  })
}

export function useDeleteDocument() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (id: string) => request<void>(`/documents/${id}`, { method: "DELETE" }),
    onSuccess: (_, id) => {
      client.removeQueries({ queryKey: keys.document(id) })
      void client.invalidateQueries({ queryKey: keys.documents, exact: true })
    },
  })
}

/** Uploads with XMLHttpRequest, because fetch cannot report how much of a body was sent. */
export function uploadDocument(file: File, onProgress: (fraction: number) => void): Promise<Document> {
  return new Promise((resolve, reject) => {
    const body = new FormData()
    body.append("file", file)
    const xhr = new XMLHttpRequest()
    xhr.open("POST", "/api/documents")
    xhr.responseType = "json"
    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable) onProgress(event.loaded / event.total)
    }
    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve(xhr.response as Document)
        return
      }
      const error = new ApiError(xhr.status, errorDetail(xhr.status, xhr.response))
      signInAgainIfSignedOut(error)
      reject(error)
    }
    xhr.onerror = () =>
      reject(new ApiError(0, { code: "network", message: "The upload was interrupted. Check your connection." }))
    xhr.send(body)
  })
}

export function useConversations() {
  return useQuery({
    queryKey: keys.conversations,
    queryFn: () => request<ConversationList>(`/conversations?limit=${config.conversationsPerPage}`),
  })
}

export function useMessages(id: string | null) {
  return useQuery({
    queryKey: keys.messages(id ?? ""),
    queryFn: () => request<Message[]>(`/conversations/${id}/messages`),
    enabled: id !== null,
  })
}

export function useCreateConversation() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: () => request<Conversation>("/conversations", { method: "POST" }),
    onSuccess: () => void client.invalidateQueries({ queryKey: keys.conversations }),
  })
}

export function useDeleteConversation() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (id: string) => request<void>(`/conversations/${id}`, { method: "DELETE" }),
    onSuccess: () => void client.invalidateQueries({ queryKey: keys.conversations }),
  })
}

export function useAsk(conversationId: string | null) {
  const client = useQueryClient()
  return useMutation({
    mutationFn: ({ conversation, question }: { conversation: string; question: string }) =>
      request<Message>(`/conversations/${conversation}/messages`, json("POST", { question })),
    onSuccess: (message) => {
      client.setQueryData<Message[]>(keys.messages(message.conversation_id), (messages) => [
        ...(messages ?? []),
        message,
      ])
      if (conversationId === null) void client.invalidateQueries({ queryKey: keys.conversations })
    },
  })
}

export function useCancel() {
  return useMutation({
    mutationFn: (message: Message) =>
      request<void>(`/conversations/${message.conversation_id}/messages/${message.id}/cancel`, {
        method: "POST",
      }),
  })
}
