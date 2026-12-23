"use client"

import * as React from "react"
import { ThemeProvider as NextThemesProvider } from "next-themes"

/** The application is shown in the light theme only. */
function ThemeProvider({ children }: { children: React.ReactNode }) {
  return (
    <NextThemesProvider
      attribute="class"
      forcedTheme="light"
      enableSystem={false}
      disableTransitionOnChange
    >
      {children}
    </NextThemesProvider>
  )
}

export { ThemeProvider }
