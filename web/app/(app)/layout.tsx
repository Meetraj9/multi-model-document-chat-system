import { redirect } from "next/navigation"

import { AppHeader } from "@/components/app/app-header"
import { getUser } from "@/lib/server/session"

export default async function SignedInLayout({ children }: { children: React.ReactNode }) {
  const user = await getUser()
  if (!user) redirect("/session/sign-in")
  return (
    <div className="flex h-svh flex-col">
      <AppHeader name={user.name} />
      <main className="flex min-h-0 flex-1 flex-col">{children}</main>
    </div>
  )
}
