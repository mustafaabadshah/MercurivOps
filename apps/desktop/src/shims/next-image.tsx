import type { CSSProperties } from "react";

// Minimal `next/image` shim for the desktop (Vite) reuse of web components.
export default function Image({ src, alt = "", width, height, style }: {
  src: string; alt?: string; width?: number; height?: number; unoptimized?: boolean; style?: CSSProperties;
}) {
  return <img src={src} alt={alt} width={width} height={height} style={style} />;
}
