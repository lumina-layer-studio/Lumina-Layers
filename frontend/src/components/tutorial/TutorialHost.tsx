import { useEffect } from "react";
import { useI18n } from "../../i18n/context";
import { useTutorialStore } from "../../stores/tutorialStore";
import { LazyDomainBoundary } from "../LazyDomainBoundary";
import { LazyTutorialTour, LazyTutorialWelcomeDialog } from "../lazyDomains";

interface TutorialHostProps {
  /**
   * True once nothing else (such as the release announcement) is on screen,
   * so the first-run welcome never stacks on another dialog.
   * 其他弹窗（如更新公告）都已关闭时为 true，避免欢迎窗与其他弹窗叠在一起。
   */
  canAutoOffer: boolean;
}

/**
 * Mounts the beginner tutorial and offers it once on first launch.
 * 挂载新手引导，并在首次启动时自动弹出一次。
 */
export function TutorialHost({ canAutoOffer }: TutorialHostProps) {
  const { t } = useI18n();
  const phase = useTutorialStore((s) => s.phase);
  const trigger = useTutorialStore((s) => s.trigger);
  const offerFirstRun = useTutorialStore((s) => s.offerFirstRun);
  const startTour = useTutorialStore((s) => s.startTour);
  const skip = useTutorialStore((s) => s.skip);
  const abortOnLoadError = useTutorialStore((s) => s.abortOnLoadError);
  const clearAutoOfferAbortedOnLoadError = useTutorialStore(
    (s) => s.clearAutoOfferAbortedOnLoadError,
  );
  const recoverInterruptedTour = useTutorialStore((s) => s.recoverInterruptedTour);

  // A reload mid-tour leaves the tour's page and panel changes persisted;
  // undo them once on mount, before any new offer.
  // 引导中途刷新会留下已持久化的页面和面板改动；挂载时先撤销，再处理新的弹出。
  useEffect(() => {
    recoverInterruptedTour();
  }, [recoverInterruptedTour]);

  useEffect(() => {
    if (canAutoOffer) {
      offerFirstRun();
    }
  }, [canAutoOffer, offerFirstRun]);

  if (phase === "touring") {
    return (
      <LazyDomainBoundary
        domain="settingsTools"
        resetKey="tutorial-touring"
        variant="overlay"
        errorLabel={t("tutorial_load_failed")}
        dismissLabel={t("tutorial_exit_restore")}
        dismissOnEscape={trigger !== "auto"}
        dismissibleWhilePending={trigger !== "auto"}
        onRetry={clearAutoOfferAbortedOnLoadError}
        onDismiss={abortOnLoadError}
      >
        <LazyTutorialTour />
      </LazyDomainBoundary>
    );
  }

  if (phase !== "welcome") {
    return null;
  }

  const handleStart = () => startTour("auto");
  const handleSkip = () => skip("welcome");
  const handleEscapeSequenceSkip = () => skip("escape_sequence");

  return (
    <LazyDomainBoundary
      domain="settingsTools"
      resetKey="tutorial-welcome"
      variant="overlay"
      errorLabel={t("tutorial_load_failed")}
      dismissLabel={t("tutorial_exit_restore")}
      dismissOnEscape={trigger !== "auto"}
      dismissibleWhilePending={trigger !== "auto"}
      onRetry={clearAutoOfferAbortedOnLoadError}
      onDismiss={abortOnLoadError}
    >
      <LazyTutorialWelcomeDialog
        open
        mandatory={trigger === "auto"}
        onStart={handleStart}
        onSkip={handleSkip}
        onEscapeSequenceSkip={handleEscapeSequenceSkip}
      />
    </LazyDomainBoundary>
  );
}
