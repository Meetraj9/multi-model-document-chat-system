import { IBM_Plex_Mono, IBM_Plex_Sans } from "next/font/google"

import "./globals.css"
import type { Metadata } from "next"

import { Providers } from "@/components/app/providers"
import { cn } from "@/lib/utils"

const fontSans = IBM_Plex_Sans({ subsets: ["latin"], variable: "--font-sans" })

const fontMono = IBM_Plex_Mono({ subsets: ["latin"], weight: ["400", "500"], variable: "--font-mono" })

export const metadata: Metadata = {
  title: "Document chat",
  description: "Ask questions about your documents and check every answer against its source.",
}

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode
}>) {
  return (
    <html
      lang="en"
      suppressHydrationWarning
      className={cn("antialiased", fontSans.variable, fontMono.variable, "font-sans")}
    >
      <body>
        <Providers>{children}</Providers>
      </body>
    </html>
  )
}
