import { useI18n } from "../i18n/context";
import Button from "./ui/Button";

export default function LuminaBoxConnectionStatus({ status, onConnect, onDisconnect, disabled, reconnectAttempt, maxReconnectAttempts, hideStatusPill = false }: {
  status: "connected" | "connecting" | "disconnected" | "disconnecting" | "handshaking" | "recovering";
  onConnect: () => void;
  onDisconnect: () => void;
  disabled?: boolean;
  reconnectAttempt?: number;
  maxReconnectAttempts?: number;
  hideStatusPill?: boolean;
}) {
  const { t } = useI18n();

  const statusConfig: Record<string, { color: string; dot: string; bgColor: string; label: string }> = {
    connected: {
      color: "text-emerald-700 dark:text-emerald-300",
      dot: "bg-emerald-500",
      bgColor: "bg-emerald-500/12 dark:bg-emerald-500/16",
      label: t("lumina_box_connection_status_good"),
    },
    connecting: {
      color: "text-blue-700 dark:text-blue-300",
      dot: "bg-blue-500 animate-pulse",
      bgColor: "bg-blue-500/12 dark:bg-blue-500/16",
      label: reconnectAttempt && maxReconnectAttempts
        ? t("lumina_box_reconnecting_attempt").replace("{attempt}", String(reconnectAttempt)).replace("{max}", String(maxReconnectAttempts))
        : t("lumina_box_material_connecting"),
    },
    handshaking: {
      color: "text-blue-700 dark:text-blue-300",
      dot: "bg-blue-500 animate-pulse",
      bgColor: "bg-blue-500/12 dark:bg-blue-500/16",
      label: t("lumina_box_serial_handshaking"),
    },
    recovering: {
      color: "text-amber-700 dark:text-amber-300",
      dot: "bg-amber-500 animate-pulse",
      bgColor: "bg-amber-500/12 dark:bg-amber-500/16",
      label: t("lumina_box_serial_recovering"),
    },
    disconnected: {
      color: "text-slate-600 dark:text-slate-300",
      dot: "bg-slate-400 dark:bg-slate-500",
      bgColor: "bg-[var(--surface-well)]",
      label: t("lumina_box_connection_status_disconnected"),
    },
    disconnecting: {
      color: "text-slate-600 dark:text-slate-300",
      dot: "bg-slate-400 animate-pulse",
      bgColor: "bg-[var(--surface-well)]",
      label: t("lumina_box_serial_disconnecting"),
    },
  };

  const config = statusConfig[status] || statusConfig.disconnected;

  return (
    <div className="flex flex-wrap items-center gap-2.5" data-testid="lumina-box-connection-status">
      {!hideStatusPill && (
        <div className={`inline-flex items-center gap-2 rounded-full px-3 py-1.5 ${config.bgColor}`}>
          <span className={`h-2 w-2 rounded-full ${config.dot}`} aria-hidden="true" />
          <span className={`text-xs font-medium ${config.color}`} role="status">
            {config.label}
          </span>
        </div>
      )}
      {status === "disconnected" ? (
        <Button
          label={t("lumina_box_serial_connect")}
          size="sm"
          disabled={disabled}
          onClick={onConnect}
        />
      ) : (
        <Button
          label={t("lumina_box_serial_disconnect")}
          size="sm"
          variant="secondary"
          disabled={status === "disconnecting"}
          onClick={onDisconnect}
        />
      )}
    </div>
  );
}
