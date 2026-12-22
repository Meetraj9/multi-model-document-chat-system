import { ChatView } from "@/components/chat/chat-view"
import { questionMaxLength } from "@/lib/server/schema"

export default async function ChatPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params
  return <ChatView conversationId={id} maxQuestionLength={questionMaxLength} />
}
