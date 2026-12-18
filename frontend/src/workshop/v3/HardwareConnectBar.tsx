import React, { useCallback, useEffect, useState } from "react";
import Button from "../../components/ui/Button";
import { workshopSerialCoordinator } from "../serial/serialBridge";
import type { HelloProbeOutcome, SerialErrorCode, SerialTransportKind } from "../serial/types";

export interface HardwareMatchCandidateDto {
  module_id: string;
  publisher: string;
  name: { "zh-CN": string; "en-US": string };
  summary: { "zh-CN": string; "en-US": string };
  version: string;
  installed: boolean;
  installed_version: string | null;
  enabled: boolean;
  update_required: boolean;
  same_context_code_warning: boolean;
  required_capabilities: string[];
  device_hint_match: boolean;
  action: "connect" | "enable_and_connect" | "update_and_connect" | "install_and_connect" | "offline_install_later";
  last_verified_at: string | null;
}

interface HardwareConnectBarProps {
  language: "zh" | "en";
  onDirectConnect?: () => void;
  onSelectCandidate?: (
    candidate: HardwareMatchCandidateDto,
    probe: Extract<HelloProbeOutcome, { status: "identified" }>,
  ) => Promise<void> | void;
}

export const HardwareConnectBar: React.FC<HardwareConnectBarProps> = ({
  language,
  onDirectConnect,
  onSelectCandidate,
}) => {
  const isZh = language === "zh";
  const [transport, setTransport] = useState<SerialTransportKind>("unavailable");
  const [transportError, setTransportError] = useState<SerialErrorCode | null>(null);
  const [probing, setProbing] = useState(false);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const [probeResult, setProbeResult] = useState<Extract<HelloProbeOutcome, { status: "identified" }> | null>(null);
  const [candidates, setCandidates] = useState<HardwareMatchCandidateDto[]>([]);
  const [lastVerifiedAt, setLastVerifiedAt] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    void workshopSerialCoordinator.detectTransport().then((res) => {
      if (!active) return;
      setTransport(res.transport);
      setTransportError(res.error ?? null);
    });
    return () => {
      active = false;
    };
  }, []);

  const handleIdentify = useCallback(async () => {
    if (probing) return;
    if (probeResult) {
      await probeResult.release();
      setProbeResult(null);
    }
    setProbing(true);
    setCandidates([]);
    setStatusMessage(null);
    try {
      // IMPORTANT: invoke serial port selection directly in the user click gesture
      // without awaiting any catalog network request first!
      const outcome = await workshopSerialCoordinator.identifyHardwareOnDemand();
      if (outcome.status === "cancelled") {
        setStatusMessage(isZh ? "已取消串口选择。" : "Serial port selection cancelled.");
        return;
      }
      if (outcome.status === "error") {
        setStatusMessage(
          isZh
            ? `串口连接失败（${outcome.error}），可改用手动选择插件。`
            : `Serial connection failed (${outcome.error}). You can select a plugin manually.`,
        );
        return;
      }
      if (outcome.status === "unidentified") {
        setStatusMessage(
          isZh
            ? "未收到公开识别回应（可能为旧固件或非探测设备），请直接手动选择对应插件。"
            : "No public identification response received. Select the matching plugin manually.",
        );
        return;
      }

      setProbeResult(outcome);
      const response = await fetch("/api/workshop/v1/v3/hardware-match", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          device_model: outcome.identity.deviceModel,
          plugin_id_hint: outcome.identity.pluginIdHint,
        }),
      });
      if (!response.ok) {
        setStatusMessage(
          isZh
            ? `已识别型号 ${outcome.identity.deviceModel}，但暂无法读取本地匹配索引。`
            : `Identified ${outcome.identity.deviceModel}, but the local match index is unavailable.`,
        );
        return;
      }
      const data = (await response.json()) as {
        candidates?: HardwareMatchCandidateDto[];
        last_verified_at?: string | null;
      };
      const list = Array.isArray(data.candidates) ? data.candidates : [];
      setCandidates(list);
      setLastVerifiedAt(data.last_verified_at ?? null);
      if (list.length === 0) {
        await outcome.release();
        setProbeResult(null);
        setStatusMessage(
          isZh
            ? `已识别设备型号 ${outcome.identity.deviceModel}，目录中暂无匹配插件，请手动选择。`
            : `Identified ${outcome.identity.deviceModel}. No matching plugin in catalog; choose manually.`,
        );
      }
    } finally {
      setProbing(false);
    }
  }, [isZh, probeResult, probing]);

  const unavailableHint =
    transportError === "serial_binding_missing"
      ? isZh
        ? "桌面串口组件未加载，可修复安装或改用支持 Web Serial 的浏览器。"
        : "Desktop serial component is not loaded. Repair installation or use a Web Serial browser."
      : isZh
        ? "当前环境不支持串口访问（需要安全上下文与 Web Serial 或桌面端）。"
        : "Serial access is unavailable in this environment.";

  return (
    <section
      aria-label={isZh ? "测色硬件连接" : "Colorimeter Hardware Connection"}
      className="rounded-[10px] bg-[var(--surface-well)] p-3"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="text-xs text-[var(--text-secondary)]">
          {transport === "unavailable"
            ? unavailableHint
            : isZh
              ? "仅选择空闲测色设备，勿选正在打印的设备、烧录器或控制台。"
              : "Select only an idle colorimeter. Do not select an active printer, programmer, or console."}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Button
            variant="primary"
            size="sm"
            disabled={transport === "unavailable" || probing}
            onClick={() => void handleIdentify()}
            label={
              probing
                ? isZh
                  ? "正在识别…"
                  : "Identifying…"
                : isZh
                  ? "连接 / 识别测色硬件"
                  : "Connect / Identify Colorimeter"
            }
          />
          {onDirectConnect ? (
            <Button
              variant="secondary"
              size="sm"
              disabled={transport === "unavailable"}
              onClick={onDirectConnect}
              label={isZh ? "已知插件，直接连接" : "Known plugin, connect directly"}
            />
          ) : null}
        </div>
      </div>

      {statusMessage ? (
        <p className="mt-2 text-xs text-[var(--text-secondary)]" role="status">
          {statusMessage}
        </p>
      ) : null}

      {probeResult && candidates.length > 0 ? (
        <div className="mt-3 space-y-2">
          <div className="flex items-center justify-between text-xs text-[var(--text-secondary)]">
            <span>
              {isZh
                ? `设备型号：${probeResult.identity.deviceModel}`
                : `Device model: ${probeResult.identity.deviceModel}`}
            </span>
            {lastVerifiedAt ? (
              <span>
                {isZh ? `上次核验：${lastVerifiedAt}` : `Last verified: ${lastVerifiedAt}`}
              </span>
            ) : null}
          </div>
          <div className="grid gap-2 sm:grid-cols-2">
            {candidates.map((item) => (
              <div
                key={item.module_id}
                className="rounded-[10px] border border-[var(--surface-card-outline)] bg-[var(--surface-card)] p-3"
              >
                <div className="flex items-start justify-between gap-2">
                  <div>
                    <div className="text-sm font-semibold text-[var(--text-primary)]">
                      {isZh ? item.name["zh-CN"] : item.name["en-US"]}
                    </div>
                    <div className="text-xs text-[var(--text-secondary)]">
                      {item.publisher} · v{item.version}
                    </div>
                  </div>
                  {item.device_hint_match ? (
                    <span className="rounded px-1.5 py-0.5 text-[11px] bg-[var(--surface-well)] text-[var(--text-secondary)]">
                      {isZh ? "设备标注" : "Device hint"}
                    </span>
                  ) : null}
                </div>
                <p className="mt-1.5 text-xs text-[var(--text-secondary)]">
                  {isZh
                    ? "该插件在同上下文运行本地代码，安装/连接前请确认发布者与版本。"
                    : "This plugin runs native same-context code. Verify publisher and version before connecting."}
                </p>
                <div className="mt-2 flex items-center justify-end gap-2">
                  <Button
                    variant="primary"
                    size="sm"
                    disabled={item.action === "offline_install_later"}
                    onClick={() => void onSelectCandidate?.(item, probeResult)}
                    label={
                      item.action === "connect"
                        ? isZh ? "直接连接" : "Connect"
                        : item.action === "enable_and_connect"
                          ? isZh ? "启用并连接" : "Enable & Connect"
                          : item.action === "update_and_connect"
                            ? isZh ? "更新后连接" : "Update & Connect"
                            : item.action === "offline_install_later"
                              ? isZh ? "联网后安装" : "Install when online"
                              : isZh ? "安装并连接" : "Install & Connect"
                    }
                  />
                </div>
              </div>
            ))}
          </div>
        </div>
      ) : null}
    </section>
  );
};
