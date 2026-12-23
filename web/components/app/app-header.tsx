"use client"

import { FileTextIcon, LogOutIcon, MessagesSquareIcon } from "lucide-react"
import Link from "next/link"
import { usePathname } from "next/navigation"

import { Avatar, AvatarFallback } from "@/components/ui/avatar"
import { Button } from "@/components/ui/button"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { cn } from "@/lib/utils"

const LINKS = [
  { href: "/", label: "Library", icon: FileTextIcon, active: (path: string) => path === "/" || path.startsWith("/documents") },
  { href: "/chat", label: "Chat", icon: MessagesSquareIcon, active: (path: string) => path.startsWith("/chat") },
]

function initials(name: string): string {
  return name
    .split(/\s+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((part) => part[0]?.toUpperCase())
    .join("")
}

export function AppHeader({ name }: { name: string }) {
  const path = usePathname()
  return (
    <header className="flex h-14 shrink-0 items-center gap-4 border-b bg-card px-4 sm:px-6">
      <Link href="/" className="text-[15px] font-medium">
        Document <span className="rounded-sm bg-marker px-1 text-marker-foreground">chat</span>
      </Link>
      <nav aria-label="Main" className="flex items-center gap-1">
        {LINKS.map(({ href, label, icon: Icon, active }) => (
          <Button
            key={href}
            variant={active(path) ? "secondary" : "ghost"}
            size="sm"
            nativeButton={false}
            render={<Link href={href} aria-current={active(path) ? "page" : undefined} />}
          >
            <Icon data-icon="inline-start" />
            {label}
          </Button>
        ))}
      </nav>
      <div className="ml-auto">
        <DropdownMenu>
          <DropdownMenuTrigger
            render={<Button variant="ghost" size="icon" aria-label={`Account: ${name}`} />}
          >
            <Avatar className="size-8">
              <AvatarFallback>{initials(name)}</AvatarFallback>
            </Avatar>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end">
            <DropdownMenuGroup>
              <DropdownMenuLabel className={cn("truncate")}>{name}</DropdownMenuLabel>
              <form action="/session/sign-out" method="post">
                <DropdownMenuItem nativeButton render={<button type="submit" className="w-full" />}>
                  <LogOutIcon />
                  Sign out
                </DropdownMenuItem>
              </form>
            </DropdownMenuGroup>
          </DropdownMenuContent>
        </DropdownMenu>
      </div>
    </header>
  )
}
