// Compatibility re-export. The toast context/provider lives in lib/ so pure
// lib code (e.g. hooks) never has to import from components/; existing
// `@/components/ui/toast-provider` imports keep working unchanged.
export { ToastProvider, useToast } from "@/lib/toast"
