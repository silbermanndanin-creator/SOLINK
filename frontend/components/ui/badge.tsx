import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "@/lib/utils";

const badgeVariants = cva("inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] font-medium whitespace-nowrap", {
  variants: {
    variant: {
      default: "border-transparent bg-primary/10 text-primary",
      secondary: "border-transparent bg-secondary text-secondary-foreground",
      outline: "text-foreground",
      critical: "border-transparent bg-destructive text-destructive-foreground",
      high: "border-transparent bg-destructive/15 text-destructive",
      medium: "border-transparent bg-warning/15 text-warning",
      low: "border-transparent bg-info/15 text-info",
      success: "border-transparent bg-success/15 text-success",
      demo: "border-warning/50 bg-warning/10 text-warning uppercase tracking-wide",
    },
  },
  defaultVariants: { variant: "default" },
});

export function Badge({ className, variant, ...props }: React.HTMLAttributes<HTMLSpanElement> & VariantProps<typeof badgeVariants>) {
  return <span className={cn(badgeVariants({ variant }), className)} {...props} />;
}
