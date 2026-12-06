import { getMachineRegistryAssetUrl } from "../../api/system";

export default function PrinterThumbnail({ path, alt }: { path: string; alt: string }) {
  return (
    <img
      src={`${getMachineRegistryAssetUrl(path)}?trim=true`}
      alt={alt}
      className="h-full w-full object-contain object-center p-1"
      loading="lazy"
    />
  );
}
