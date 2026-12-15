"use client";
import { ThemeProvider as NT, useTheme } from "next-themes";
import { Moon, Sun } from "lucide-react";
import { useEffect, useState } from "react";

export function ThemeProvider({ children }: { children: React.ReactNode }) {
  return <NT attribute="class" defaultTheme="system" enableSystem>{children}</NT>;
}
export function ThemeToggle() {
  const { resolvedTheme, setTheme } = useTheme();
  const [mounted, setMounted] = useState(false);
  useEffect(() => setMounted(true), []);
  if (!mounted) return <span className="size-9" />;
  const dark = resolvedTheme === "dark";
  return (
    <button onClick={() => setTheme(dark ? "light" : "dark")} className="rounded-md p-2 hover:bg-muted"
            aria-label={dark ? "Switch to light mode" : "Switch to dark mode"} title="Toggle theme">
      {dark ? <Sun className="size-4" /> : <Moon className="size-4" />}
    </button>
  );
}
