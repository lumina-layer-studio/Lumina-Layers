import { useLayoutEffect, useRef, type ReactNode } from "react";
import { createRoot, events, extend, type RootState } from "@react-three/fiber";
import { AmbientLight, BufferAttribute, BufferGeometry, DirectionalLight, Group, LineBasicMaterial, LineLoop,
  Mesh, MeshBasicMaterial, PlaneGeometry, WebGLRenderer } from "three";

extend({ AmbientLight, BufferAttribute, BufferGeometry, DirectionalLight, Group, LineBasicMaterial, LineLoop,
  Mesh, MeshBasicMaterial, PlaneGeometry });

/** Initialize on the actual display canvas so a denied context can select the DOM face before Three starts. */
export default function BoxCanvas({ children, onFailed }: { children: ReactNode; onFailed(): void }) {
  const host = useRef<HTMLDivElement>(null);
  const ready = useRef<ReturnType<typeof createRoot<HTMLCanvasElement>> | null>(null);
  const content = useRef(children);
  useLayoutEffect(() => { content.current = children; ready.current?.render(children); }, [children]);
  useLayoutEffect(() => {
    const element = host.current!;
    const canvas = document.createElement("canvas");
    canvas.style.display = "block";
    let active = true;
    let state: RootState | undefined;
    let root: typeof ready.current = null;
    let renderer: WebGLRenderer | undefined;
    const resize = () => {
      const { width, height, top, left } = element.getBoundingClientRect();
      state?.setSize(width, height, top, left);
    };
    const observer = new ResizeObserver(resize);
    const lost = (event: Event) => { event.preventDefault(); if (active) onFailed(); };
    const setup = async () => {
      if (!active) return;
      const attrs = { antialias: true, alpha: true, powerPreference: "default" as const };
      const context = canvas.getContext("webgl2", attrs);
      if (!context || !("getParameter" in context)) { onFailed(); return; }
      element.appendChild(canvas);
      renderer = new WebGLRenderer({ canvas, context, ...attrs });
      canvas.addEventListener("webglcontextlost", lost);
      root = createRoot(canvas);
      await root.configure({ gl: renderer, events, frameloop: "demand", dpr: [1, 2],
        size: element.getBoundingClientRect(), camera: { position: [20, -64, 134], up: [0,0,1], fov: 38, near: 1, far: 700 },
        onCreated: result => { state = result; result.events.connect?.(element); resize(); },
      });
      if (!active) return;
      ready.current = root;
      root.render(content.current);
      observer.observe(element);
    };
    void Promise.resolve().then(setup).catch(() => { if (active) onFailed(); });
    return () => {
      active = false;
      observer.disconnect();
      canvas.removeEventListener("webglcontextlost", lost);
      ready.current = null;
      if (root) root.unmount();
      else renderer?.dispose();
      canvas.remove();
    };
  }, [onFailed]);
  return <div ref={host} className="relative h-full w-full overflow-hidden" />;
}
