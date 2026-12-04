import { cn } from '@/lib/utils';

/** The app icon, served from `public/` in the browser and the desktop build. */
export const APP_ICON_SRC = `${import.meta.env.BASE_URL}pwa-192x192.png`;

/**
 * The ALP app icon. It is decorative: every place that shows it also shows
 * the name "ALP" as text, so screen readers skip the image.
 */
export function AppIcon({ size, className }: { size: number; className?: string }) {
  return (
    <img
      src={APP_ICON_SRC}
      alt=""
      width={size}
      height={size}
      draggable={false}
      className={cn('select-none rounded-[22%]', className)}
      style={{ width: size, height: size }}
    />
  );
}
