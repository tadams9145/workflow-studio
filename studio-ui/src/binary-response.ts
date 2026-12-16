/**
 * A decoder for an answer whose body is bytes, such as a pinned attachment. The page's gated
 * request helper reads the body as a blob for it, rather than as text, so the bytes arrive
 * unchanged, through the same gate and sign-in as every other request.
 */
export type BinaryDecode<T> = { readonly bytes: (body: Blob) => Promise<T> };

/** Text decoders are functions; a binary decoder is the one object with `bytes`. */
export function isBinaryDecode<T>(decode: unknown): decode is BinaryDecode<T> {
  return typeof decode === "object" && decode !== null && "bytes" in decode;
}

/** The body itself, as a blob. */
export const asBlob: BinaryDecode<Blob> = { bytes: async (body) => body };
