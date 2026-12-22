/** Random keys for editor rows and idempotent task creation, including HTTP origins. */
export function newIdentifier() {
  const bytes = crypto.getRandomValues(new Uint8Array(16))
  return Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('')
}
