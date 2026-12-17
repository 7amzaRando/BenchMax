import { type ClassValue, clsx } from "clsx"
import { twMerge } from "tailwind-merge"

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs))
}

/**
 * Human-readable message for an unknown thrown value.
 *
 * React/TS errors arrive as `unknown` in catch clauses; most are `Error`s, but
 * fetch/API failures can also be strings or objects with a `message` field.
 * Always returns a non-empty string so a toast/dialog never renders "undefined".
 */
export function errorMessage(e: unknown, fallback = 'Unexpected error'): string {
  if (e instanceof Error) return e.message || fallback
  if (typeof e === 'string' && e.trim()) return e
  if (e && typeof e === 'object' && 'message' in e) {
    const msg = (e as { message?: unknown }).message
    if (typeof msg === 'string' && msg.trim()) return msg
  }
  return fallback
}

/** Compare two values by their own enumerable keys (one level deep). */
export function shallowEqual<T>(a: T, b: T): boolean {
  if (Object.is(a, b)) return true
  if (typeof a !== 'object' || a === null || typeof b !== 'object' || b === null) return false
  if (Array.isArray(a) !== Array.isArray(b)) return false
  const aKeys = Object.keys(a) as (keyof T)[]
  const bKeys = Object.keys(b) as (keyof T)[]
  if (aKeys.length !== bKeys.length) return false
  for (const key of aKeys) {
    if (!Object.prototype.hasOwnProperty.call(b, key)) return false
    if (!Object.is(a[key], (b as T)[key])) return false
  }
  return true
}
