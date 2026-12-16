import * as React from "react";
import { cn } from "@/lib/utils";

export const Input = React.forwardRef<HTMLInputElement, React.InputHTMLAttributes<HTMLInputElement>>(({ className, ...p }, ref) =>
  <input ref={ref} className={cn("flex h-9 w-full rounded-md border border-input bg-card px-3 py-1 text-sm shadow-sm placeholder:text-muted-foreground disabled:opacity-50", className)} {...p} />);
Input.displayName = "Input";

export const Select = React.forwardRef<HTMLSelectElement, React.SelectHTMLAttributes<HTMLSelectElement>>(({ className, ...p }, ref) =>
  <select ref={ref} className={cn("flex h-9 w-full rounded-md border border-input bg-card px-2 py-1 text-sm shadow-sm disabled:opacity-50", className)} {...p} />);
Select.displayName = "Select";

export const Textarea = React.forwardRef<HTMLTextAreaElement, React.TextareaHTMLAttributes<HTMLTextAreaElement>>(({ className, ...p }, ref) =>
  <textarea ref={ref} className={cn("flex min-h-20 w-full rounded-md border border-input bg-card px-3 py-2 text-sm shadow-sm placeholder:text-muted-foreground", className)} {...p} />);
Textarea.displayName = "Textarea";

export function Label({ className, ...p }: React.LabelHTMLAttributes<HTMLLabelElement>) {
  return <label className={cn("text-xs font-medium text-muted-foreground", className)} {...p} />;
}

// Links the label to a single form control (htmlFor/id) so screen readers and getByLabel find it.
export function Field({ label, children, className }: { label: string; children: React.ReactNode; className?: string }) {
  const auto = React.useId();
  let control = children;
  let id: string | undefined;
  if (React.isValidElement<{ id?: string }>(children) && typeof children.type !== "symbol") {
    id = children.props.id ?? auto;
    if (!children.props.id) control = React.cloneElement(children, { id });
  }
  return <div className={cn("flex flex-col gap-1", className)}><Label htmlFor={id}>{label}</Label>{control}</div>;
}
