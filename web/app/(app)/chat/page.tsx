import { ChatView } from "@/components/chat/chat-view"
import { questionMaxLength } from "@/lib/server/schema"

export default function NewChatPage() {
  return <ChatView conversationId={null} maxQuestionLength={questionMaxLength} />
}
