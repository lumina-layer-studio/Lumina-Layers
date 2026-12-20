/**
 * Lumina Studio - Core Translation Dictionary & Domain Registry
 * Core keys load eagerly with the app shell; domain-exclusive dictionaries
 * live in `./domains/*.ts` and register on demand when their domain loads.
 */
import splashTranslations from "../../../electron/splash-text.json";
import { projectTranslations } from "./projects";

export type TranslationEntry = Record<"zh" | "en", string>;

export const translations: Record<string, TranslationEntry> = {
  common_axis_x: { zh: "X", en: "X" },
  common_axis_y: { zh: "Y", en: "Y" },
  common_axis_z: { zh: "Z", en: "Z" },
  common_unit_mm_symbol: { zh: "mm", en: "mm" },
  model_surface_rotation_tooltip: { zh: "旋转角度提示", en: "Rotation angle" },
  ...splashTranslations,
  common_loading: { zh: "正在加载…", en: "Loading…" },
  lazy_domain_reload_app: { zh: "刷新版本", en: "Reload app" },
  lazy_domain_stale_hint: {
    zh: "应用资源可能已更新，请先保留当前草稿后刷新页面。",
    en: "App assets may have been updated. Keep your draft and reload if retrying fails.",
  },
  lazy_domain_3d_load_failed: {
    zh: "3D 预览模块加载失败，请重试。",
    en: "Failed to load the 3D preview module. Please retry.",
  },
  lazy_domain_surface_load_failed: {
    zh: "模型贴图选面模块加载失败，请重试。",
    en: "Failed to load the 3D surface selector. Please retry.",
  },
  tutorial_load_failed: {
    zh: "新手引导加载失败，已保留当前工作区。",
    en: "Failed to load the tutorial. Your workspace is preserved.",
  },
  tutorial_exit_restore: { zh: "退出引导", en: "Exit tutorial" },
  resources_materials: { zh: "耗材档案", en: "Material profiles" },
  resource_feedback_open: { zh: "反馈", en: "Feedback" },
  resource_feedback_title: { zh: "资源反馈", en: "Resource feedback" },
  resource_feedback_contributor: { zh: "投稿者", en: "Contributor" },
  resource_feedback_identity: { zh: "账号编号", en: "Account ID" },
  resource_feedback_legacy: { zh: "暂无投稿者信息", en: "Contributor unknown" },
  resource_feedback_target: { zh: "资源版本", en: "Resource version" },
  resource_feedback_meta_toggle: { zh: "编号与版本信息", en: "IDs & version" },
  resource_feedback_reply_label: { zh: "处理回复", en: "Maintainer reply" },
  resource_feedback_category: { zh: "问题类型", en: "Issue type" },
  resource_feedback_category_attribution: { zh: "来源或署名有误", en: "Source or attribution" },
  resource_feedback_category_incorrect_data: { zh: "校准数据或参数有误", en: "Calibration or specs" },
  resource_feedback_category_unsafe_link: { zh: "购买链接失效或有误", en: "Broken or wrong link" },
  resource_feedback_category_other: { zh: "其他问题", en: "Other" },
  resource_feedback_message: { zh: "问题描述", en: "Description" },
  resource_feedback_message_placeholder: { zh: "请说明具体问题，方便核对处理…", en: "Describe what needs attention…" },
  resource_feedback_min_length: { zh: "至少 10 字", en: "Min 10 chars" },
  resource_feedback_evidence: { zh: "参考链接（选填）", en: "Reference URL (optional)" },
  resource_feedback_supplements: { zh: "补充资料（选填）", en: "Attachments & links (optional)" },
  resource_feedback_details: { zh: "查看附件与链接", en: "Attachments & links" },
  resource_feedback_add_image: { zh: "添加截图", en: "Add screenshots" },
  resource_feedback_image_hint: { zh: "支持直接粘贴或拖入，最多 3 张", en: "Paste or drop up to 3 images" },
  resource_feedback_remove_image: { zh: "移除截图", en: "Remove screenshot" },
  resource_feedback_image_number: { zh: "截图 {number}", en: "Screenshot {number}" },
  resource_feedback_image_limit: { zh: "最多添加 3 张截图。", en: "Up to 3 screenshots allowed." },
  resource_feedback_image_format: { zh: "请选择 JPG、PNG 或 WebP 图片。", en: "Choose a JPG, PNG, or WebP image." },
  resource_feedback_image_large: { zh: "图片过大，请换一张较小的图片。", en: "Image is too large. Choose a smaller file." },
  resource_feedback_image_failed: { zh: "图片读取失败，请更换其他图片。", en: "Failed to process image. Try another file." },
  resource_feedback_image_load_failed: { zh: "截图加载失败，请重试。", en: "Failed to load screenshots. Please retry." },
  resource_feedback_image_upload_failed: { zh: "截图上传失败，可移除截图后仅提交文字。", en: "Screenshot upload failed. Remove images to submit text only." },
  resource_feedback_view_link: { zh: "打开参考链接", en: "Open reference link" },
  resource_feedback_save_image: { zh: "保存原图", en: "Save image" },
  resource_feedback_url_example: { zh: "https://example.com/page", en: "https://example.com/page" },
  resource_feedback_submit: { zh: "提交反馈", en: "Submit feedback" },
  resource_feedback_verify: { zh: "登录后可查看反馈记录", en: "Sign in to view your feedback" },
  resource_feedback_verify_email: { zh: "提交反馈前请先验证邮箱", en: "Verify your email to submit feedback" },
  community_verify_email: { zh: "验证邮箱", en: "Verify email" },
  community_verification_check: { zh: "刷新验证状态", en: "Recheck status" },
  resource_feedback_load_failed: { zh: "加载失败，请重试。", en: "Failed to load. Please retry." },
  resource_feedback_submit_failed: { zh: "提交失败，请重试。", en: "Submission failed. Please retry." },
  resource_feedback_receipts: { zh: "我的反馈记录", en: "My feedback" },
  resource_feedback_empty: { zh: "暂无反馈记录", en: "No feedback submitted yet" },
  resource_feedback_more: { zh: "加载更多", en: "Load more" },
  resource_feedback_receipt: { zh: "单号", en: "ID" },
  resource_feedback_status_open: { zh: "待处理", en: "Pending" },
  resource_feedback_status_resolved: { zh: "已处理", en: "Resolved" },
  resource_feedback_status_dismissed: { zh: "已回复", en: "Replied" },
  resources_luts: { zh: "LUT", en: "LUTs" },
  resources_mirror_catalog: { zh: "镜像目录", en: "Mirror catalog" },
  resources_source_settings: { zh: "来源设置", en: "Source settings" },
  resources_source_check: { zh: "测试连接", en: "Test connection" },
  resources_source_check_failed: { zh: "连接失败，请重试或切换其他来源。", en: "Connection failed. Retry or switch sources." },
  resources_source_default: { zh: "默认线路", en: "Default source" },
  resources_source_default_registry: { zh: "耗材服务器（默认）", en: "Registry server (default)" },
  resources_source_default_github: { zh: "GitHub（默认）", en: "GitHub (default)" },
  resources_source_default_disabled: { zh: "停用云端目录（默认）", en: "Cloud catalog disabled (default)" },
  resources_source_custom: { zh: "自定义镜像", en: "Custom mirror" },
  resources_source_address: { zh: "镜像地址", en: "Mirror URL" },
  resources_source_example: { zh: "https://example.com/public/v1", en: "https://example.com/public/v1" },
  resources_source_current: { zh: "当前线路", en: "Active source" },
  resources_source_addresses: { zh: "查看实际接口地址", en: "View endpoint URLs" },
  resources_source_apply: { zh: "应用来源", en: "Apply source" },
  resources_source_saved: { zh: "已保存", en: "Saved" },
  resources_source_save_failed: { zh: "保存失败，请重试。", en: "Failed to save. Please retry." },
  resources_source_invalid_settings: { zh: "来源配置异常，已切回默认线路。", en: "Invalid source config; reverted to default." },
  resources_source_state_ready: { zh: "连接正常", en: "Connected" },
  resources_source_state_cached: { zh: "当前显示本地缓存，下载需联网", en: "Using local cache; internet needed for downloads" },
  resources_source_state_error: { zh: "连接失败，可重试或切换来源", en: "Connection failed; retry or switch sources" },
  resources_source_loading: { zh: "正在检测…", en: "Checking…" },
  resources_source_unchecked: { zh: "待检测", en: "Not checked yet" },
  resources_source_checked_at: { zh: "上次同步", en: "Last synced" },
  resources_source_unconfigured: { zh: "未配置", en: "Not configured" },
  resources_source_disabled_catalog: { zh: "云端目录未启用", en: "Cloud catalog disabled" },
  resources_source_pending_apply: { zh: "已修改来源，点击「应用来源」后生效。", en: "Source changed — click Apply source to switch." },
  resources_source_disabled_hint: { zh: "当前默认停用云端目录，可切换为 GitHub 目录或自定义镜像。", en: "Cloud catalog is disabled by default. Switch to GitHub catalog or a custom mirror." },
  community_account: { zh: "社区账号", en: "Community account" },
  community_disconnected: { zh: "未连接", en: "Not connected" },
  community_connected: { zh: "已连接社区账号", en: "Community account connected" },
  community_login_details: { zh: "登录信息", en: "Session info" },
  community_remembered: { zh: "已记住账号，下次自动登录。", en: "Remembered on this device." },
  community_session_only: { zh: "重启软件后需要重新登录。", en: "Valid until Studio restarts." },
  community_web_account: { zh: "管理邮箱与设备", en: "Account & devices" },
  community_disconnect_incomplete: { zh: "本机已断开，如需彻底撤销请前往网页端移除设备。", en: "Disconnected locally. Remove this device on the web to revoke access." },
  contribution_device_hint: { zh: "连接码 10 分钟内有效；闲置超过 90 天或满一年需重新授权。", en: "Code valid for 10 minutes. Re-authorize after 90 days idle or 1 year." },
  community_manage: { zh: "管理连接", en: "Manage" },
  community_unavailable: { zh: "当前环境未开启社区账号服务。", en: "Community account service is unavailable." },
  community_failed: { zh: "社区服务暂不可用，请稍后重试。", en: "Community service unavailable. Please retry." },
  community_err_invalid_url: { zh: "社区服务器地址无效，请检查来源设置。", en: "Invalid community server URL. Check source settings." },
  community_err_invalid_credentials: { zh: "服务器返回的设备授权信息无效，请重新连接。", en: "Invalid device credentials returned by server. Please reconnect." },
  community_err_unconfigured: { zh: "当前未配置社区服务器。", en: "Community server is not configured." },
  community_err_archive_too_large: { zh: "资源包大小超出投稿上限。", en: "Resource archive exceeds the submission size limit." },
  community_err_unreachable: { zh: "无法连接耗材服务器，请检查网络或代理设置后重试。", en: "Could not reach the material server. Check your connection and retry." },
  community_err_reconnect: { zh: "账号授权已失效，请重新连接社区账号后再试。", en: "Account session expired. Reconnect your community account and try again." },
  community_err_server_outdated: { zh: "当前资源服务器尚未开启社区功能。", en: "This resource server does not support Studio community features yet." },
  community_err_request_failed: { zh: "无法完成耗材服务器请求，请检查网络或代理设置后重试。", en: "The material server could not complete the request. Check your network or proxy and retry." },
  community_err_invalid_response: { zh: "社区服务器响应格式异常，请稍后重试。", en: "Invalid response from community server. Please retry." },
  community_err_connect_first: { zh: "请先连接社区账号。", en: "Connect your community account first." },
  community_err_local_access: { zh: "请从本机地址（localhost 或 127.0.0.1）打开 Studio，刷新后重试。", en: "Open Studio at its local address (localhost or 127.0.0.1), reload, and try again." },
  community_err_wrong_account_form: { zh: "当前连接的不是原投稿账号，请切回原账号后重新打开。", en: "Switch back to the original submitting account and reopen the form." },
  community_err_not_owner: { zh: "该版本不属于当前连接的账号。", en: "This revision does not belong to the connected account." },
  community_err_snapshot_failed: { zh: "公开互动统计加载失败，请稍后重试。", en: "Could not load public activity stats. Please retry." },
  community_err_activity_failed: { zh: "账号互动记录加载失败，请稍后重试。", en: "Could not load account activity. Please retry." },
  community_err_account_changed: { zh: "当前连接的账号已变更，请重试。", en: "Connected account changed. Please try again." },
  community_err_account_changed_report: { zh: "当前连接的账号已变更，请重新打开反馈窗口。", en: "Connected account changed. Please reopen the feedback dialog." },
  community_err_account_changed_form: { zh: "当前连接的账号已变更，请重新打开表单并确认署名。", en: "Connected account changed. Reopen the form and confirm attribution." },
  community_err_revise_first: { zh: "请先修改内容后再重新提交审核。", en: "Update the submission details before resubmitting for review." },
  community_resource_unavailable: { zh: "该资源暂不支持点赞与收藏。", en: "Likes and saves unavailable for this item." },
  community_download_sync_failed: { zh: "已下载到本地，账号记录稍后同步。", en: "Downloaded locally; account history will sync later." },
  community_like: { zh: "点赞", en: "Like" },
  community_unlike: { zh: "取消点赞", en: "Unlike" },
  community_save: { zh: "收藏到账号", en: "Save to account" },
  community_unsave: { zh: "取消账号收藏", en: "Unsave from account" },
  community_downloaders: { zh: "下载人数", en: "Downloads" },
  community_download_count_hint: { zh: "按账号去重统计，重复下载不累加。", en: "Unique signed-in users; repeat downloads count once." },
  community_filter: { zh: "账号资源筛选", en: "Account filter" },
  community_filter_all: { zh: "全部资源", en: "All resources" },
  community_filter_liked: { zh: "我的点赞", en: "My likes" },
  community_filter_saved: { zh: "我的收藏", en: "My saved" },
  community_filter_downloaded: { zh: "我的下载", en: "My downloads" },
  community_local_common: { zh: "本机常用", en: "Pinned locally" },
  community_local_pin: { zh: "设为本机常用", en: "Pin locally" },
  community_local_unpin: { zh: "取消本机常用", en: "Unpin locally" },
  community_local_hint: { zh: "仅保存在当前电脑，不随账号同步。", en: "Stored on this device only." },
  community_saved_browse: { zh: "从云端收藏中挑选", en: "Browse cloud saved" },
  contribution_open: { zh: "贡献到公共库", en: "Share to public library" },
  contribution_history: { zh: "我的投稿", en: "My submissions" },
  contribution_history_section: { zh: "投稿记录", en: "Submissions" },
  contribution_regional_names: { zh: "分地区商品名（选填）", en: "Regional names (optional)" },
  contribution_name_cn: { zh: "国内商品名", en: "China product name" },
  contribution_name_intl: { zh: "海外商品名", en: "International name" },
  contribution_add_link: { zh: "添加购买链接", en: "Add purchase link" },
  contribution_remove_link: { zh: "删除", en: "Remove" },
  contribution_link_item: { zh: "链接 {number}", en: "Link {number}" },
  contribution_link_label: { zh: "渠道备注（选填，如官方旗舰店）", en: "Store label (optional)" },
  contribution_edit_revision: { zh: "修改资料", en: "Edit details" },
  contribution_revision_hint: { zh: "审核通过后将更新线上公开信息。", en: "Public listing updates once approved." },
  contribution_withdraw: { zh: "撤回审核", en: "Withdraw" },
  contribution_withdraw_hint: { zh: "撤回后可重新编辑或再次提交审核。", en: "Withdraw to edit or resubmit later." },
  contribution_withdraw_confirm: { zh: "确认撤回", en: "Confirm withdraw" },
  contribution_resubmit: { zh: "重新提交", en: "Resubmit" },
  contribution_status_withdrawn: { zh: "已撤回", en: "Withdrawn" },
  contribution_update_existing: { zh: "更新已发布的同名投稿（选填）", en: "Update an existing submission (optional)" },
  contribution_update_target: { zh: "选择原投稿", en: "Target submission" },
  contribution_new_resource: { zh: "作为新资源发布", en: "Publish as new resource" },
  contribution_update_hint: { zh: "关联同一组耗材的既有投稿后，原点赞与收藏数会保留。", en: "Link an existing submission for the same filaments to keep its likes and saves." },
  contribution_attribution: { zh: "公开署名", en: "Attribution" },
  contribution_connect: { zh: "连接社区账号", en: "Connect account" },
  contribution_disconnect: { zh: "断开连接", en: "Disconnect" },
  contribution_account_hint: { zh: "与耗材库网页共用账号与投稿记录。", en: "Shares account and submissions with the web library." },
  contribution_unavailable: { zh: "当前未配置投稿服务，本地资源仍可正常使用。", en: "Submission service not configured; local files work normally." },
  contribution_code: { zh: "授权连接码", en: "Verification code" },
  contribution_browser: { zh: "打开耗材库", en: "Open web library" },
  contribution_browser_error: {
    zh: "无法打开系统浏览器。请检查默认浏览器设置后重试。",
    en: "Could not open the system browser. Check your default browser settings and try again.",
  },
  contribution_approve_hint: { zh: "前往耗材库网页登录，核对下方连接码并确认授权。", en: "Sign in on the web library, verify the code below, and approve." },
  contribution_waiting: { zh: "等待网页确认，授权后将自动连接…", en: "Waiting for web approval…" },
  contribution_restart: { zh: "重新连接", en: "New code" },
  contribution_connection_lifetime: { zh: "有效期说明", en: "Session duration" },
  contribution_custom_value: { zh: "未收录？可直接输入新名称", en: "Not listed? Type a custom name" },
  contribution_check: { zh: "检查连接", en: "Check status" },
  contribution_session_hint: { zh: "连接码 10 分钟内有效；当前会话最长保持 12 小时，重启后需重新登录。", en: "Code expires in 10 minutes. Session lasts up to 12 hours or until restart." },
  contribution_name: { zh: "显示名称", en: "Display name" },
  contribution_sku: { zh: "官方货号 / SKU", en: "SKU / Part No." },
  contribution_size: { zh: "{size} KB", en: "{size} KB" },
  contribution_layer_height: { zh: "层高 {height} mm", en: "Layer height {height} mm" },
  contribution_product_link: { zh: "购买链接（选填）", en: "Purchase links (optional)" },
  contribution_market: { zh: "适用地区", en: "Region" },
  contribution_market_all: { zh: "通用", en: "Global" },
  contribution_market_cn: { zh: "中国大陆", en: "Mainland China" },
  contribution_market_intl: { zh: "海外市场", en: "International" },
  contribution_use_profile: { zh: "快捷带入本地耗材档案", en: "Prefill from local profile" },
  contribution_manual: { zh: "手动填写", en: "Enter manually" },
  contribution_consent: { zh: "确认来源与署名属实，并已获得公开分享这些数据的许可", en: "I confirm the attribution and have permission to share this data publicly" },
  contribution_original_consent: { zh: "确认来源与署名属实，我同意按 Lumina 数据协议 1.0 公开这份原创数据", en: "I confirm the attribution and agree to publish this original data under Lumina Data License 1.0" },
  resources_license: { zh: "使用许可", en: "Usage license" },
  resources_data_license: { zh: "投稿数据协议说明", en: "Contribution data terms" },
  resources_lumina_license: { zh: "Lumina 数据使用协议 1.0", en: "Lumina Data License 1.0" },
  resources_license_unspecified: { zh: "未标注", en: "Not specified" },
  contribution_origin: { zh: "数据来源", en: "Data source" },
  contribution_auto_title: { zh: "自动贡献新校准", en: "Auto-share new calibrations" },
  contribution_auto_on: { zh: "已开启", en: "On" },
  contribution_auto_off: { zh: "未开启", en: "Off" },
  contribution_auto_scope: { zh: "保存新校准后自动加入上传队列；资料不全时会提醒补齐。", en: "Queue new calibrations automatically; prompts if details are incomplete." },
  contribution_auto_verify: { zh: "连接账号并完成邮箱验证后可开启。", en: "Connect an account with a verified email to enable." },
  contribution_auto_consent: { zh: "同意按数据协议自动分享今后的本人校准：允许接单打印，禁止售卖数据", en: "Auto-share my future calibrations: paid printing allowed; selling the data prohibited" },
  contribution_auto_enable: { zh: "开启自动贡献", en: "Enable auto-share" },
  contribution_auto_disable: { zh: "关闭自动贡献", en: "Disable auto-share" },
  contribution_queue_title: { zh: "待上传队列", en: "Upload queue" },
  contribution_queue_queued: { zh: "等待上传", en: "Queued" },
  contribution_queue_sending: { zh: "正在上传", en: "Uploading" },
  contribution_queue_needs_review: { zh: "待补全信息", en: "Needs info" },
  contribution_queue_paused: { zh: "已暂停", en: "Paused" },
  contribution_queue_other_account: { zh: "需切回原提交账号处理", en: "Switch back to the submitting account" },
  contribution_queue_review: { zh: "补全资料", en: "Complete info" },
  contribution_queue_pause: { zh: "暂停", en: "Pause" },
  contribution_queue_retry: { zh: "继续上传", en: "Resume" },
  contribution_queue_cancel: { zh: "移除", en: "Remove" },
  contribution_queue_confirmed: { zh: "已加入上传队列", en: "Added to upload queue" },
  contribution_queue_reason_connection: { zh: "登录状态已过期，重新连接后即可继续上传。", en: "Session expired. Reconnect to resume upload." },
  contribution_queue_reason_upload: { zh: "上传中断，请点击重试。", en: "Upload interrupted. Please retry." },
  contribution_queue_reason_snapshot: { zh: "本地快照读取失败，请重新从详情页提交。", en: "Local snapshot unreadable. Please submit again." },
  contribution_queue_reason_print_photo: { zh: "请补全梯度卡 / 校准板与真实打印成品实拍后再提交审核。", en: "Attach the required calibration card/board and finished print photos before submitting." },
  contribution_print_photos: { zh: "实拍核验凭证（必填）", en: "Print verification photos (required)" },
  contribution_print_photos_materials: { zh: "实拍核验凭证（必填，共 3–4 张）", en: "Print verification photos (required, 3–4 total)" },
  contribution_print_photos_luts: { zh: "实拍核验凭证（必填，共 2–4 张）", en: "Print verification photos (required, 2–4 total)" },
  contribution_print_photos_optional: { zh: "实拍核验凭证（可选替换，最多 4 张）", en: "Print verification photos (optional replacement, up to 4)" },
  contribution_print_photos_hint: { zh: "上传梯度卡、校准板与真实打印成品实拍图，支持选择、拖拽或粘贴（JPG / PNG / WebP，自动去除 EXIF 定位隐私）。", en: "Upload real photos of your printed calibration card/board and finished print. Supports file picker, drag-drop, or paste (EXIF metadata stripped automatically)." },
  contribution_print_photos_privacy_note: { zh: "支持点击对应卡片上传、拖拽图片到槽位或粘贴（JPG / PNG / WebP，单张压缩后 < 1 MB，自动去除 EXIF 定位与相机隐私）。", en: "Click a slot, drag onto a card, or paste (JPG / PNG / WebP; EXIF location & camera metadata stripped automatically)." },
  contribution_print_slot_white_card: { zh: "白底梯度卡实拍", en: "White-backing gradient card" },
  contribution_print_slot_white_card_hint: { zh: "均匀光源平拍白底梯度卡（必传 1 张）", en: "Flat photo of the gradient card on white backing (1 required)" },
  contribution_print_slot_black_card: { zh: "黑底梯度卡实拍", en: "Black-backing gradient card" },
  contribution_print_slot_black_card_hint: { zh: "同一光源平拍黑底梯度卡（必传 1 张）", en: "Flat photo of the gradient card on black backing (1 required)" },
  contribution_print_slot_calibration_board: { zh: "校准色卡板实拍", en: "Calibration board photo" },
  contribution_print_slot_calibration_board_hint: { zh: "单板上传 1 张；5 色 / 8 色双板请上传 A/B 共 2 张", en: "1 photo for single board, or 2 photos for dual A/B boards" },
  contribution_print_slot_finished_print: { zh: "真实打印成品实拍", en: "Finished 3D print photo" },
  contribution_print_slot_finished_print_hint: { zh: "至少 1 张使用该耗材或预设实际打印出的浮雕 / 样件实拍（1–2 张）", en: "At least 1 real photo of a finished print made with this filament or LUT (1–2 photos)" },
  contribution_print_slot_upload: { zh: "上传实拍", en: "Upload photo" },
  contribution_print_slot_replace: { zh: "更换照片", en: "Replace" },
  contribution_print_slot_add_more: { zh: "再加 1 张", en: "Add 2nd" },
  contribution_print_slot_ready: { zh: "已上传", en: "Ready" },
  contribution_print_slot_required: { zh: "必传", en: "Required" },
  contribution_print_photos_add: { zh: "上传实拍照片", en: "Add print photo" },
  contribution_print_photos_remove: { zh: "移除照片", en: "Remove photo" },
  contribution_snapshot_failed: { zh: "已保存到本地，自动入队失败，可在详情页手动贡献。", en: "Saved locally, but auto-queue failed. Share manually from details." },
  contribution_status_queued: { zh: "等待上传", en: "Queued" },
  contribution_origin_choose: { zh: "请选择数据来源", en: "Select data source" },
  contribution_origin_original: { zh: "本人实测校准", en: "Calibrated by me" },
  contribution_origin_update_original: { zh: "提交后会更新你的原投稿。", en: "This submission will update your original contribution." },
  contribution_origin_adapted: { zh: "基于他人数据调整", en: "Adapted from existing data" },
  contribution_origin_redistributed: { zh: "获授权代发 / 搬运", en: "Shared with permission" },
  contribution_origin_linked: { zh: "关联的原公开资源", en: "Linked source resource" },
  contribution_origin_ambiguous: { zh: "公共库中已有相同数据，请填写原始来源链接。", en: "Matching public data exists. Please provide the original source URL." },
  contribution_original_author: { zh: "原作者", en: "Original author" },
  contribution_source_url: { zh: "原发布链接", en: "Source URL" },
  contribution_rights_basis: { zh: "授权依据或协议", en: "License or permission" },
  resource_origin_declaration: { zh: "来源声明", en: "Origin" },
  resource_origin_original: { zh: "作者实测校准", en: "Author calibrated" },
  resource_origin_adapted: { zh: "基于已有数据调整", en: "Adapted" },
  resource_origin_redistributed: { zh: "获授权代发", en: "Shared with permission" },
  resource_origin_revision: { zh: "原资源版本", en: "Base revision" },
  contribution_submit: { zh: "提交审核", en: "Submit for review" },
  contribution_received: { zh: "已提交审核", en: "Submitted" },
  contribution_preparing: { zh: "正在读取资源…", en: "Reading resource…" },
  contribution_prepare_invalid: { zh: "校准数据校验未通过，请检查本地文件后重试。", en: "Calibration check failed. Verify local files and retry." },
  contribution_retry_prepare: { zh: "重试读取", en: "Retry" },
  contribution_failed: { zh: "操作失败，请重试。", en: "Action failed. Please retry." },
  contribution_refresh: { zh: "刷新", en: "Refresh" },
  contribution_history_empty: { zh: "暂无投稿记录", en: "No submissions yet" },
  contribution_web_history: { zh: "前往网页端管理投稿", en: "Manage on web" },
  contribution_manage: { zh: "网页查看", en: "Open on web" },
  contribution_material: { zh: "耗材档案", en: "Material profile" },
  contribution_lut: { zh: "LUT", en: "LUT" },
  contribution_status_draft: { zh: "草稿", en: "Draft" },
  contribution_status_pending: { zh: "待审核", en: "Pending review" },
  contribution_status_published: { zh: "已发布", en: "Published" },
  contribution_status_approved: { zh: "已发布", en: "Published" },
  contribution_status_needs_changes: { zh: "待修改", en: "Changes requested" },
  contribution_status_rejected: { zh: "未通过", en: "Rejected" },
  contribution_status_unpublished: { zh: "已下架", en: "Unlisted" },
  contribution_save_lut: { zh: "保存到本地并分享", en: "Save locally & share" },
  resources_filter_group: { zh: "筛选资源", en: "Filter resources" },
  resources_filter_brand: { zh: "品牌", en: "Brand" },
  resources_filter_material: { zh: "材质", en: "Material" },
  resources_filter_series: { zh: "系列", en: "Series" },
  resources_filter_color: { zh: "色系", en: "Color" },
  resources_filter_count: { zh: "色数", en: "Colors" },
  resources_filter_search: { zh: "筛选{field}…", en: "Filter {field}…" },
  resources_filter_loading: { zh: "正在加载目录…", en: "Loading catalog…" },
  resources_filter_failed: { zh: "筛选项加载不完整，请重试。", en: "Failed to load all filter options. Retry." },
  resources_filter_no_options: { zh: "无匹配筛选项", en: "No matching options" },
  resources_filter_done: { zh: "完成", en: "Done" },
  resources_filter_color_hint: { zh: "按色系快速归类浏览", en: "Grouped by color family" },
  resources_filter_lut_colors_hint: { zh: "同时包含所选的全部原料色系", en: "Matches LUTs containing all selected color families" },
  common_close: { zh: "关闭", en: "Close" },
  common_cancel: { zh: "取消", en: "Cancel" },
  material_guide_title: { zh: "试试耗材档案配色", en: "Try material profiles" },
  material_guide_body: { zh: "每卷耗材单独建档，后续可跨品牌自由混搭，换一卷料无需重打整套色卡。", en: "Profile each spool once and mix them freely—swap one filament without recalibrating the whole palette." },
  material_guide_find: { zh: "查找我的耗材", en: "Find my filaments" },
  material_guide_hint: { zh: "试试耗材档案配色", en: "Try material profiles" },
  material_guide_learn: { zh: "了解耗材档案", en: "About material profiles" },
  material_guide_cards: { zh: "了解梯度卡", en: "How gradient cards work" },
  material_guide_dismiss: { zh: "关闭引导，不再提示", en: "Dismiss guide" },
  material_guide_explanation: { zh: "梯度卡用于建立单种耗材的档案：每种耗材打印黑白底各一张并拍照提取。建好后日常转换直接勾选档案即可。", en: "Gradient cards profile a single filament from white- and black-backed test prints. For daily conversions, just pick saved profiles." },
  material_guide_example: { zh: "比如红黄蓝白四色里想换一款蓝色，只需下载或校准新蓝色的档案，其余三卷档案直接沿用。", en: "For example, to swap blue in a 4-color set, just download or calibrate the new blue profile and keep the rest." },
  material_guide_conditions: { zh: "请确认品牌、系列、色号与校准层高一致；跨品牌混搭需注意打印温度兼容。原有经典 LUT 仍可照常使用。", en: "Match brand, series, color code, and layer height; check temperature compatibility when mixing brands. Classic LUTs remain available." },
  material_guide_picker_hint: { zh: "先挑本地档案，没有可去云端或离线包下载；点击确认后才会切换配色来源。", en: "Pick local profiles or download from cloud/offline packs. Color source switches only after you confirm." },
  material_guide_use_preview: { zh: "使用这些耗材预览", en: "Preview with these" },
  material_guide_use: { zh: "使用这些耗材", en: "Use selected filaments" },
  material_guide_select_required: { zh: "请至少勾选一份耗材档案。", en: "Select at least one material profile." },
  material_guide_create_missing: { zh: "没有同款？去建档", en: "No match? Calibrate one" },
  material_guide_add_to_palette: { zh: "加入当前配色", en: "Add to current palette" },
  material_guide_return_lut: { zh: "切回原 LUT", en: "Back to previous LUT" },
  "settings.filament_market": { zh: "耗材包装名称", en: "Filament naming region" },
  resources_original_name: { zh: "原始档案名", en: "Original profile name" },
  resources_lut_original_name: { zh: "原始文件名", en: "Original LUT name" },
  resources_color_name: { zh: "颜色名称", en: "Color name" },
  resources_mixed_brands: { zh: "混合品牌", en: "Mixed brands" },
  resources_color_count: { zh: "{count} 色", en: "{count} colors" },
  resources_channel_name: { zh: "通道 {number}", en: "Channel {number}" },
  resources_series: { zh: "产品系列", en: "Series" },
  resources_brand_support: { zh: "适配与支持", en: "Compatibility and support" },
  resources_polymaker_support: {
    zh: "Panchroma PLA 适配中，Polymaker 提供耗材与赞助支持。",
    en: "Panchroma PLA compatibility is in progress, with filament and sponsorship support from Polymaker.",
  },
  resources_polymaker_disclaimer: {
    zh: "Logo 仅表示耗材适配及实际提供的支持，不代表 Polymaker 对 Lumina Studio 软件整体或打印效果的认证或保证。",
    en: "The logo indicates filament compatibility and support only, and does not imply Polymaker certification or warranty for Lumina Studio or print results.",
  },
  resources_description: { zh: "备注说明", en: "Notes" },
  resources_lut_description: { zh: "备注说明", en: "Notes" },
  resources_contributor: { zh: "贡献者", en: "Contributor" },
  resources_purchase: { zh: "购买渠道", en: "Purchase links" },
  resources_product_page: { zh: "商品链接", en: "Product URL" },
  resources_used_colors: { zh: "耗材通道", en: "Filament slots" },
  resources_colors_missing: { zh: "未标注具体耗材", en: "Filaments not specified" },
  resources_product_code: { zh: "色号 / 货号", en: "Color code / SKU" },
  resources_lut_calibration_board: { zh: "校准板", en: "Calibration board" },
  resources_lut_base_board: { zh: "基础板", en: "Base" },
  resources_lut_extension_board: { zh: "扩展板", en: "Extension" },
  resources_lut_letter_board: { zh: "{letter} 板", en: "Board {letter}" },
  resources_lut_numbered_board: { zh: "第 {page} / {total} 张", en: "Board {page} of {total}" },
  resources_lut_recipe_count: { zh: "{count} 条配方", en: "{count} recipes" },
  resources_lut_recipe_overview: { zh: "配方色表", en: "Recipe palette" },
  resources_lut_no_board: { zh: "暂无色板数据", en: "No board data" },
  resources_lut_no_preview_short: { zh: "无预览", en: "No preview" },
  resources_lut_loading_board: { zh: "加载色卡…", en: "Loading…" },
  resources_lut_preview_failed: { zh: "色卡加载失败，可以重试。", en: "Failed to load board previews. Retry." },
  resources_lut_switch_board: { zh: "切换校准板", en: "Switch board" },
  resources_lut_flip_board: { zh: "{current}，点击查看{next}", en: "{current} — click for {next}" },
  resources_lut_previous_board: { zh: "上一张校准板", en: "Previous board" },
  resources_lut_next_board: { zh: "下一张校准板", en: "Next board" },
  resources_thumbnail_caption_measured: { zh: "实测梯度", en: "Measured" },
  resources_thumbnail_caption_illustrative: { zh: "代表色示意", en: "Illustrative" },
  resources_thumbnail_caption_unknown: { zh: "暂无配色", en: "No color" },
  resources_color_description: { zh: "颜色说明", en: "Color notes" },
  resources_alias_search_partial: { zh: "完整索引加载失败，当前仅匹配服务端基础结果。", en: "Full index unavailable; showing basic server matches only." },
  resources_in_bundle: { zh: "可离线添加", en: "In offline pack" },
  resources_local_available: { zh: "已在本地", en: "In library" },
  resources_offline_empty: { zh: "暂无离线资源", en: "No offline resources" },
  resources_browse_materials: { zh: "去云端找耗材", en: "Browse cloud filaments" },
  resources_find_first_material: { zh: "本地还没有耗材，查找第一份档案…", en: "No local profiles yet — find your first…" },
  resources_find_first_lut: { zh: "本地还没有 LUT，查找第一份…", en: "No local LUTs yet — find your first…" },
  resources_browse_luts: { zh: "去云端找 LUT", en: "Browse cloud LUTs" },
  resources_browse_public: { zh: "去公开库查找", en: "Browse public library" },
  resources_import: { zh: "导入本地文件", en: "Import local file" },
  resources_calibrate: { zh: "自己校准", en: "Calibrate new" },
  resources_use_for_task: { zh: "用于当前任务", en: "Use in current task" },
  resources_calibration_return_hint: { zh: "已保存，可直接带回刚才的选择列表。", en: "Saved — add directly to your previous selection." },
  resources_calibration_task_changed: { zh: "已存入本地库；原转换任务已变动，请返回转换页重新选择。", en: "Saved to library. The conversion task changed—reselect it in Converter." },
  resources_calibration_return_failed: { zh: "未能带回校准结果，请重试。", en: "Could not apply calibration result. Retry." },
  resources_materials_empty: { zh: "本地暂无耗材档案", en: "No local material profiles" },
  resources_luts_empty: { zh: "本地暂无 LUT", en: "No local LUTs" },
  resources_materials_intro: { zh: "可从公开库按品牌、系列和色号按需下载，也可打印黑白梯度卡自行建档。", en: "Download profiles by brand and color code from the public library, or print gradient cards to calibrate your own." },
  resources_luts_intro: { zh: "可按耗材品牌和配色组合从公开库下载，也可导入本地文件或打印校准板提取。", en: "Download LUTs matching your filament set, import local files, or extract from printed calibration boards." },
  resources_library_cleared: { zh: "本地资源已被移除，可前往云端目录重新按需添加。", en: "Local resources were removed. Browse the cloud catalog to add what you need." },
  resources_no_matches: { zh: "没有符合筛选条件的资源。", en: "No matching resources." },
  resources_clear_search: { zh: "清空搜索", en: "Clear search" },
  resources_clear_filters: { zh: "清除筛选", en: "Clear filters" },
  resources_search_incomplete: { zh: "已加载的条目中暂未找到，完整目录仍在加载。", en: "No matches yet—still loading the rest of the catalog." },
  resources_offline_loading: { zh: "正在读取离线包…", en: "Loading offline pack…" },
  resources_retry: { zh: "重试", en: "Retry" },
  resources_status_failed: { zh: "资源状态读取失败，请重试；本地已有资源仍可正常使用。", en: "Status check failed. Retry; existing local files still work." },
  resources_source_not_configured: { zh: "未配置在线目录，可直接导入本地文件。", en: "Online catalog not configured. Import local files instead." },
  resources_browse_offline: { zh: "从离线包挑选", en: "Browse offline pack" },
  resources_cloud_catalog: { zh: "云端目录", en: "Cloud catalog" },
  resources_github_catalog: { zh: "GitHub 目录", en: "GitHub catalog" },
  community_snapshot_counts: { zh: "统计时间", en: "Snapshot" },
  resources_offline_catalog: { zh: "离线包", en: "Offline pack" },
  resources_catalog_source: { zh: "资源来源", en: "Resource source" },
  resources_offline_search: { zh: "搜索品牌、系列、色号或作者…", en: "Search brand, series, code, or author…" },
  resources_add_local: { zh: "添加到本地", en: "Add to library" },
  resources_added_named: { zh: "已将「{name}」添加到本地。", en: "Added “{name}” to library." },
  resources_offline_busy: { zh: "正在添加其他资源，请稍候。", en: "Another item is being added. Please wait." },
  resources_seed_missing: { zh: "未找到随包离线资源，请改用在线目录下载。", en: "Offline pack missing. Download from the online catalog instead." },
  resources_seed_damaged: { zh: "离线资源包校验失败，请改用在线目录或重新安装软件。", en: "Offline pack corrupted. Use the online catalog or reinstall." },
  resources_offline_failed: { zh: "离线资源读取失败，请重试。", en: "Failed to read offline pack. Retry." },
  resources_cached_catalog: { zh: "当前显示本地缓存目录，下载新资源需联网。", en: "Showing cached catalog; internet connection required to download." },
  resources_previous_catalog: { zh: "刷新失败，当前显示上次缓存的目录。", en: "Refresh failed; showing previously cached catalog." },
  resources_back_to_picker: { zh: "返回本地选择", en: "Back to local list" },
  resources_installed_pick: { zh: "已添加到本地库，返回列表勾选即可使用。", en: "Added to library—return to the list to select it." },
  resources_imported_pick: { zh: "导入成功，勾选后点击完成即可使用。", en: "Imported—select it and click Done." },
  resources_task_changed: { zh: "当前图片或颜色模式已改变，请重新选择资源。", en: "Image or color mode changed. Please reselect resources." },
  resources_incompatible_lut: { zh: "所选 LUT 的颜色模式或通道不兼容，请选择同模式 LUT。", en: "Selected LUTs have incompatible color modes or channels." },
  resources_lut_unavailable: { zh: "所选 LUT 文件缺失或无法读取，请恢复文件或取消勾选。", en: "Selected LUT file is missing or unreadable. Restore or deselect it." },
  resources_mode_change: { zh: "所选 LUT 为 {mode}，确认后将自动切换颜色模式。", en: "Selected LUT uses {mode}; confirming will switch color mode." },
  resources_confirm_mode: { zh: "使用 {mode} 模式", en: "Use {mode}" },
  ...projectTranslations,
  converter_session_expired: {
    zh: "会话已过期，请重新预览。图片和参数已保留。",
    en: "The session expired. Your image and settings are preserved; run preview again.",
  },
  resources_redownload: { zh: "重新下载", en: "Redownload" },
  resources_install_filter: { zh: "安装状态", en: "Install status" },
  resources_updated_named: { zh: "已更新「{name}」", en: "Updated “{name}”" },
  resources_redownloaded_named: { zh: "已重新下载「{name}」", en: "Redownloaded “{name}”" },
  resources_version_differs: { zh: "与本地当前版本不同", en: "Differs from local version" },
  resources_local_modified: { zh: "本地文件已改动", en: "Modified locally" },
  resources_history_unavailable: { zh: "本地备份文件缺失或已改动，无法恢复", en: "Backup file missing or modified; cannot restore" },
  resources_history_preserve: { zh: "切换版本不会影响已打开项目正在使用的文件。", en: "Open projects keep using their current file." },
  resources_history_failed: { zh: "恢复失败，请刷新版本记录后重试。", en: "Restore failed. Refresh history and retry." },
  desktop_menu_about: { zh: "关于 Lumina Studio", en: "About Lumina Studio" },
  desktop_menu_settings: { zh: "设置…", en: "Settings…" },
  desktop_menu_services: { zh: "服务", en: "Services" },
  desktop_menu_hide: { zh: "隐藏 Lumina Studio", en: "Hide Lumina Studio" },
  desktop_menu_hideOthers: { zh: "隐藏其他", en: "Hide Others" },
  desktop_menu_unhide: { zh: "显示全部", en: "Show All" },
  desktop_menu_quit: { zh: "退出 Lumina Studio", en: "Quit Lumina Studio" },
  desktop_menu_file: { zh: "文件", en: "File" },
  desktop_menu_import: { zh: "导入图片 / SVG / 分享卡…", en: "Import image / SVG / share card…" },
  desktop_menu_export: { zh: "保存已生成文件…", en: "Save generated file…" },
  desktop_menu_close: { zh: "关闭窗口", en: "Close Window" },
  desktop_menu_edit: { zh: "编辑", en: "Edit" },
  desktop_menu_undo: { zh: "撤销", en: "Undo" },
  desktop_menu_redo: { zh: "重做", en: "Redo" },
  desktop_menu_cut: { zh: "剪切", en: "Cut" },
  desktop_menu_copy: { zh: "复制", en: "Copy" },
  desktop_menu_paste: { zh: "粘贴", en: "Paste" },
  desktop_menu_selectAll: { zh: "全选", en: "Select All" },
  desktop_menu_view: { zh: "显示", en: "View" },
  desktop_menu_zoomIn: { zh: "放大界面", en: "Zoom In" },
  desktop_menu_zoomOut: { zh: "缩小界面", en: "Zoom Out" },
  desktop_menu_resetZoom: { zh: "实际大小（100%）", en: "Actual Size (100%)" },
  desktop_menu_togglefullscreen: { zh: "切换全屏", en: "Toggle Full Screen" },
  desktop_menu_window: { zh: "窗口", en: "Window" },
  desktop_menu_minimize: { zh: "最小化", en: "Minimize" },
  desktop_menu_zoom: { zh: "缩放窗口", en: "Zoom Window" },
  desktop_menu_front: { zh: "前置全部窗口", en: "Bring All to Front" },
  desktop_menu_help: { zh: "帮助", en: "Help" },
  desktop_menu_docs: { zh: "Lumina Studio 使用文档", en: "Lumina Studio Documentation" },
  desktop_menu_report: { zh: "反馈问题…", en: "Report a Problem…" },
  conversion_preset_inline_label: { zh: "预设", en: "Preset" },
  conversion_preset_project: { zh: "当前项目参数", en: "Current project settings" },
  conversion_preset_invalid_name: { zh: "请输入 1–40 个字符的名称", en: "Enter a name with 1–40 characters" },
  conversion_preset_missing: { zh: "此预设已不存在，请重新选择", en: "This preset no longer exists. Please select another." },
  conversion_preset_last: { zh: "上次使用", en: "Last used" },
  conversion_preset_save: { zh: "保存为预设", en: "Save as preset" },
  conversion_preset_modified: { zh: "已修改", en: "Modified" },
  conversion_preset_update: { zh: "更新预设", en: "Update preset" },
  conversion_preset_dirty_hint: { zh: "本次修改不会覆盖原预设", en: "Changes do not overwrite the saved preset" },
  conversion_preset_title: { zh: "保存为参数预设", en: "Save parameter preset" },
  conversion_preset_name: { zh: "预设名称", en: "Preset name" },
  conversion_preset_name_hint: { zh: "例如：日常单面板画", en: "e.g. Everyday single-sided art" },
  conversion_preset_duplicate: { zh: "已有同名预设，请换一个名称", en: "A preset with this name already exists" },
  conversion_preset_long_edge: { zh: "长边", en: "Long edge" },
  conversion_preset_include: { zh: "保存内容", en: "Settings to save" },
  conversion_preset_scope: { zh: "尺寸记录长边；未勾选的设置在应用时保持当前值。", en: "Size records the long edge. Unchecked settings keep their current values when applying the preset." },
  conversion_preset_cancel: { zh: "取消", en: "Cancel" },
  conversion_preset_confirm: { zh: "保存预设", en: "Save preset" },
  conversion_preset_material: { zh: "耗材档案", en: "Material archive" },
  conversion_preset_lut: { zh: "经典 LUT", en: "Classic LUT" },
  conversion_preset_single: { zh: "单面", en: "Single-sided" },
  conversion_preset_double: { zh: "双面", en: "Double-sided" },
  conversion_preset_rename: { zh: "重命名当前预设", en: "Rename current preset" },
  conversion_preset_delete: { zh: "删除当前预设", en: "Delete current preset" },
  conversion_preset_delete_hint: { zh: "删除“{name}”？当前正在使用的参数会保留。", en: "Delete “{name}”? Your current parameters will be kept." },
  conversion_preset_layer_height: { zh: "层高", en: "Layer height" },
  conversion_preset_layers: { zh: "层", en: "layers" },
  conversion_preset_dynamic: { zh: "动态", en: "Dynamic" },
  conversion_preset_fixed: { zh: "固定", en: "Fixed" },
  conversion_preset_coating_on: { zh: "涂层开启", en: "Coating on" },
  conversion_preset_coating_off: { zh: "涂层关闭", en: "Coating off" },
  recipe_export_wait_edits: {
    zh: "编辑或选区仍在提交，请等待完成或同步编辑状态后再保存。",
    en: "An edit or selection is still being committed. Wait for it to finish or synchronize the editor before saving.",
  },
  recipe_editor_restore_unconfirmed: {
    zh: "尚未确认项目局部编辑的恢复结果，原项目数据已保留，请重新预览。",
    en: "The restored project edits could not be confirmed. Your project data is preserved; run preview again.",
  },
  native_material_edit_button: { zh: "耗材配置…", en: "Filament settings…" },
  native_material_edit_title: { zh: "耗材配置", en: "Filament settings" },
  native_material_close: { zh: "关闭", en: "Close" },
  native_material_edit_description: {
    zh: "为每种材料选择切片软件中的耗材预设和兼容打印板。保存后用于下次生成，不会立即生成文件。",
    en: "Choose a slicer filament preset for each material and a compatible build plate. These choices will be saved for the next generation without generating a file now.",
  },
  native_material_edit_cancel: { zh: "取消", en: "Cancel" },
  native_material_edit_save: { zh: "保存选择", en: "Save choices" },
  native_material_load_failed: { zh: "无法读取打印耗材预设，请重试。", en: "Could not load filament presets. Please retry." },
  native_material_rechecking: { zh: "正在检查耗材预设和打印板兼容性…", en: "Checking filament presets and build plate compatibility…" },
  native_material_recheck: { zh: "重新检查", en: "Check again" },
  native_material_recheck_failed: { zh: "未能重新检查耗材与打印板兼容性，草稿已保留，请重试。", en: "Could not recheck filament and build plate compatibility. Your draft is preserved; please retry." },
  native_material_template_managed: {
    zh: "当前导出使用导入的 3MF 模板，耗材预设由该模板管理。",
    en: "The imported 3MF template manages the filament presets for this export.",
  },
  native_material_dialog_title: { zh: "确认打印耗材", en: "Confirm print filaments" },
  native_material_dialog_description: {
    zh: "请为每种材料选择切片软件中的耗材预设和兼容打印板。确认后会继续生成。",
    en: "Choose a slicer filament preset for each material and a compatible build plate. Generation will continue after confirmation.",
  },
  native_material_build_plate: { zh: "兼容打印板", en: "Compatible build plate" },
  native_material_choose_plate: { zh: "选择打印板", en: "Choose a build plate" },
  native_material_profile: { zh: "切片软件耗材预设", en: "Slicer filament preset" },
  native_material_choose_profile: { zh: "请选择耗材预设", en: "Choose a filament preset" },
  native_material_automatic: { zh: "自动匹配：{profile}", en: "Automatic: {profile}" },
  native_material_automatic_option: { zh: "自动匹配", en: "Automatic" },
  native_material_external_spool: { zh: "外置料盘耗材", en: "External spool filament" },
  native_material_external_spool_missing: {
    zh: "此前选定的外置耗材「{material}」在此项目中不可用。请选择当前耗材或确认使用自动分配。",
    en: "The saved external filament “{material}” is unavailable in this project. Choose a current filament or confirm Automatic.",
  },
  native_material_external_spool_duplicate: {
    zh: "部分耗材同名。要单独指定其中一种，请先给它设置唯一名称。",
    en: "Some filaments share a name. Give the filament a unique name to select it for the external spool.",
  },
  native_material_external_spool_help: {
    zh: "选择 X2D 外置料盘上实际安装的耗材，其余耗材由 AMS 供料。",
    en: "Choose the filament loaded on the X2D external spool. The AMS supplies the other filaments.",
  },
  native_material_selected: { zh: "已选择：{profile}", en: "Selected: {profile}" },
  native_material_cancel: { zh: "取消生成", en: "Cancel generation" },
  native_material_apply: { zh: "确认并继续生成", en: "Confirm and continue" },
  native_material_no_compatible_plate: {
    zh: "当前耗材预设组合没有共同兼容的打印板。请调整耗材预设或设备后重试。",
    en: "The current filament presets have no compatible build plate in common. Change the presets or machine and try again.",
  },
  native_material_ambiguous: {
    zh: "“{material}”对应多个 {type} 耗材预设，请选择实际使用的耗材。",
    en: "Several {type} presets match “{material}”. Choose the filament you will use.",
  },
  native_material_plate_incompatible: {
    zh: "“{material}”当前选择的耗材预设不支持“{plate}”，请更换预设或打印板。",
    en: "The selected filament preset for “{material}” does not support “{plate}”. Choose another preset or build plate.",
  },
  native_material_unavailable: {
    zh: "当前设备和喷嘴没有可用的 {type} 原生耗材预设（材料：“{material}”）。请调整材料或设备后重试。",
    en: "No native {type} filament preset is available for this machine and nozzle (material: “{material}”). Change the materials or machine and try again.",
  },
  native_material_selection_invalid: {
    zh: "“{material}”之前选择的耗材预设不适用于当前设备或打印板，请重新选择。",
    en: "The previous preset for “{material}” does not support the current machine or build plate. Choose it again.",
  },
  native_material_settings_incompatible: {
    zh: "这组耗材预设的共同设置无法组合。请选择可共同使用的原生预设，或导入切片软件中已配置好的 3MF 模板。",
    en: "These filament presets have incompatible shared settings. Choose compatible native presets or import a 3MF template configured in your slicer.",
  },
  tool_capacity_exceeded: {
    zh: "已选用 {selected} 个耗材槽位，当前机型最多支持 {capacity} 个。请减少耗材数量、关闭镀层或更换机型。",
    en: "This print uses {selected} filament slots. The selected printer supports up to {capacity}. Use fewer filaments, turn off coating, or choose another printer.",
  },
  native_material_tool_capacity_without_counts: {
    zh: "所需的耗材槽位超过当前机型上限。请减少耗材数量、关闭镀层或更换机型。",
    en: "This print exceeds the selected printer’s filament slot limit. Use fewer filaments, turn off coating, or choose another printer.",
  },
  native_material_issue_unknown: {
    zh: "当前耗材配置未通过检查。请检查耗材预设、打印板和机型设置后重试。",
    en: "This filament configuration did not pass validation. Check the filament presets, build plate, and printer, then try again.",
  },
  file_save_saved: { zh: "文件已保存", en: "File saved" },
  file_save_download_started: { zh: "已开始下载", en: "Download started" },
  file_save_failed: { zh: "保存失败，请检查文件名、目标目录权限和可用空间后重试。", en: "Save failed. Check the filename, folder permissions and available space, then retry." },
  file_save_too_large: { zh: "文件超过 128 MiB 保存上限，请减小图像后重试。", en: "The file exceeds the 128 MiB save limit. Reduce the image size and retry." },
  app_starting: { zh: "正在启动 Lumina", en: "Starting Lumina" },
  app_starting_detail: {
    zh: "正在等待本机服务就绪，首次启动可能需要更久。连接成功后会自动进入，无需刷新；如果一直停留在此处，请检查启动器或终端中的错误。",
    en: "Waiting for the local service. The first start may take longer. Lumina will open automatically when connected; no refresh is needed. If this screen remains, check the launcher or terminal for errors.",
  },
  app_subtitle: {
    zh: "多材料3D打印色彩系统 | v1.6.3",
    en: "Multi-Material 3D Print Color System | v1.6.3",
  },
  app_panel_controls: {
    zh: "面板控件",
    en: "Panel Controls",
  },
  header_menu_label: {
    zh: "更多选项",
    en: "More options",
  },
  credits_title: { zh: "致谢", en: "Credits" },
  credits_close: { zh: "返回关于", en: "Back to About" },
  about_close: { zh: "返回工作区", en: "Back to workspace" },
  about_name: { zh: "Lumina Studio 2", en: "Lumina Studio 2" },
  about_version: { zh: "版本 {version}", en: "Version {version}" },
  about_website: { zh: "官网", en: "Website" },
  about_github: { zh: "GitHub", en: "GitHub" },
  credits_loading: { zh: "正在加载名单…", en: "Loading credits…" },
  credits_load_error: { zh: "暂时无法加载名单", en: "The credits could not be loaded" },
  credits_retry: { zh: "重试", en: "Retry" },
  credits_cached: { zh: "已载入上次保存的名单", en: "Showing the last saved credits" },
  credits_search_placeholder: { zh: "寻找你的名字", en: "Find your name" },
  credits_clear_search: { zh: "清空搜索", en: "Clear search" },
  credits_search_results: { zh: "搜索结果", en: "Search results" },
  credits_search_no_results: { zh: "未找到匹配的姓名", en: "No matching names" },
  credits_sponsor_effects: { zh: "赞助特效", en: "Sponsor effects" },
  credits_motion: { zh: "动态效果", en: "Motion" },
  credits_canvas_label: { zh: "致谢气泡墙", en: "Credits bubble garden" },
  credits_source: { zh: "来自 {{source}}", en: "From {{source}}" },
  credits_found: { zh: "找到了：{{name}}", en: "Found: {{name}}" },
  header_menu_language_target: {
    zh: "English",
    en: "中文",
  },
  header_menu_dark_mode: {
    zh: "深色模式",
    en: "Dark mode",
  },
  header_menu_repro_mode: {
    zh: "复现模式",
    en: "Reproduction mode",
  },
  header_menu_repro_mode_ticket: {
    zh: "复现模式 · {{ticket}}",
    en: "Reproduction mode · {{ticket}}",
  },
  bug_report_button_label: {
    zh: "反馈问题",
    en: "Report a bug",
  },
  bug_report_button_tooltip: {
    zh: "向开发者发送 bug 反馈",
    en: "Send a bug report to the developer",
  },
  error_ticket_prompt_title: { zh: "出现了一个错误", en: "Something went wrong" },
  error_ticket_prompt_body: {
    zh: "是否提交问题工单？工单会附带这条错误信息和最近的操作记录，便于定位原因。",
    en: "Submit a bug ticket? It includes this error and your recent actions to help the developer find the cause.",
  },
  error_ticket_prompt_local: {
    zh: "可以在 GitHub 提交问题，也可以先下载脱敏诊断包。应用不会自动上传。",
    en: "Report this on GitHub or download a redacted diagnostics ZIP first. Nothing is uploaded automatically.",
  },
  error_ticket_prompt_submit: { zh: "提交工单", en: "Submit ticket" },
  error_ticket_prompt_dismiss: { zh: "暂不", en: "Not now" },
  error_ticket_prompt_suppress: { zh: "本次不再提示", en: "Don't ask again this session" },
  error_ticket_prompt_close: { zh: "关闭提示", en: "Close prompt" },
  error_ticket_preset_intro: {
    zh: "请简单描述出错前你在做什么：",
    en: "Please briefly describe what you were doing before the error:",
  },
  error_ticket_preset_header: { zh: "—— 自动记录的错误信息 ——", en: "--- Auto-captured error ---" },
  error_ticket_preset_kind_label: { zh: "类型", en: "Type" },
  error_ticket_preset_kind_api: { zh: "接口错误", en: "API error" },
  error_ticket_preset_kind_client: { zh: "前端运行错误", en: "Frontend runtime error" },
  error_ticket_preset_path_label: { zh: "接口", en: "Endpoint" },
  error_ticket_preset_request_id_label: { zh: "请求 ID", en: "Request ID" },
  error_ticket_preset_message_label: { zh: "错误信息", en: "Message" },
  error_ticket_preset_time_label: { zh: "时间", en: "Time" },
  bug_report_modal_title: {
    zh: "反馈问题",
    en: "Report a bug",
  },
  bug_report_modal_context_summary_heading: {
    zh: "上下文摘要",
    en: "Context summary",
  },
  api_error_http_400: {
    zh: "请求数据无效，请检查填写的值。",
    en: "Request data is invalid. Please check the entered values.",
  },
  api_error_http_401: {
    zh: "继续操作前需要先完成登录或认证。",
    en: "Authentication is required before this action can continue.",
  },
  api_error_http_402: {
    zh: "此操作需要可用额度或付款状态后才能继续。",
    en: "This action requires an available quota or payment before it can continue.",
  },
  api_error_http_403: {
    zh: "你没有权限执行此操作。",
    en: "You do not have permission to perform this action.",
  },
  api_error_http_404: {
    zh: "请求的资源不存在或已过期。",
    en: "The requested resource was not found or has expired.",
  },
  api_error_http_405: {
    zh: "所选接口不支持此操作。",
    en: "This action is not supported by the selected API endpoint.",
  },
  api_error_http_408: {
    zh: "服务器未能在超时前完成请求。",
    en: "The request timed out before the server could finish.",
  },
  api_error_http_409: {
    zh: "请求与当前服务器状态冲突。",
    en: "The request conflicts with the current server state.",
  },
  api_error_http_413: {
    zh: "上传文件或请求内容过大。",
    en: "The uploaded file or request is too large.",
  },
  api_error_http_415: {
    zh: "服务器不支持此文件类型。",
    en: "This file type is not supported by the server.",
  },
  api_error_http_422: {
    zh: "请求缺少必填数据或包含无效值。",
    en: "The request is missing required data or contains invalid values.",
  },
  api_error_editor_project_export_failed: {
    zh: "无法保存编辑快照。当前编辑仍保留在画布中；请保留窗口，检查预览和可用存储后再保存。",
    en: "The editor snapshot could not be saved. Current edits remain on the canvas; keep this window open, check the preview and available storage, then save again.",
  },
  api_error_editor_project_invalid: {
    zh: "编辑快照损坏、格式不受支持，或与当前原图及预览不匹配。请使用完整工程及对应原图重新打开。",
    en: "The editor snapshot is damaged, unsupported, or does not match the current source and preview. Reopen the complete project with its matching source image.",
  },
  project_recovery_paused: {
    zh: "自动恢复保存已暂停，当前修改尚未保存。继续编辑或手动保存后会重试。原因：{message}",
    en: "Recovery saving is paused; current changes are not saved. Editing again or saving manually will retry. Reason: {message}",
  },
  api_error_material_archive_unavailable: {
    zh: "所选耗材已不可用或缺少校准数据。请从耗材库重新选择，或导入完整的耗材档案。",
    en: "A selected material is unavailable or missing calibration data. Choose a material from your library or import a complete material archive.",
  },
  api_error_vector_native_requires_svg: {
    zh: "矢量建模模式仅支持 SVG 文件。请上传 SVG，或切换到“高保真”或“像素艺术”模式。",
    en: "Vector Native mode requires an SVG file. Upload an SVG, or switch to High-Fidelity or Pixel Art mode.",
  },
  api_error_template_layout: {
    zh: "{slicer} 模板字段 {field} 无法从 {source} 个源槽映射到所需的 {target} 个槽。请在原切片器中检查耗材配置，重新保存并导入模板。",
    en: "The {slicer} template field {field} cannot map {source} source slots to {target} requested slots. Check the filament settings in the original slicer, then save and import the template again.",
  },
  api_error_template_slot_capacity: {
    zh: "当前模型需要 {requiredSlots} 个耗材槽，但所选 3MF 模板只有 {availableSlots} 个。请换用至少 {requiredSlots} 槽的模板，或减少模型使用的耗材。",
    en: "This model needs {requiredSlots} material slots, but the selected 3MF template has {availableSlots}. Choose a template with at least {requiredSlots} slots or use fewer materials.",
  },
  api_error_template_material_mapping: {
    zh: "所选 3MF 模板的喷头分配不完整。请在 Bambu Studio 中为每种耗材指定喷头，或选择自动耗材分组，然后保存并重新导入模板。",
    en: "The selected 3MF template has incomplete nozzle assignments. In Bambu Studio, assign every material to a nozzle or choose automatic material grouping, then save and import the template again.",
  },
  api_error_preview_worker_crashed: {
    zh: "预览进程意外退出。图片过大或路径过于复杂时，内存可能不足。原图和当前设置已保留，请简化路径或降低图片分辨率后重试。",
    en: "The preview process stopped unexpectedly. Complex paths or a large image may have exhausted memory. Your image and settings are intact. Simplify the paths or lower the image resolution and retry.",
  },
  api_error_preview_expired: {
    zh: "当前预览已过期（图片与参数均已保留），请重新运行预览。",
    en: "The current preview has expired (your image and settings are intact). Run preview again.",
  },
  api_error_registry_catalog_missing: {
    zh: "未找到云端耗材目录（HTTP 404）。请在「来源设置」中检查目录地址后重试。",
    en: "Could not find the material catalog (HTTP 404). Check the catalog address in Source Settings and retry.",
  },
  api_error_registry_unavailable: {
    zh: "耗材服务暂不可用，请检查网络连接或来源地址后重试。",
    en: "The material catalog service is temporarily unavailable. Check your connection or source address and retry.",
  },
  api_error_out_of_memory: {
    zh: "当前任务所需内存超出可用上限。请适当调小目标尺寸、降低像素密度，或关闭其他占内存的程序后重试。",
    en: "Not enough available memory for this task. Reduce the target size or pixel density, or close memory-heavy apps and retry.",
  },
  api_error_internal_stage: {
    zh: "{stage}遇到意外错误。若重试后仍然出现，可附上请求 ID 提交问题工单。",
    en: "{stage} ran into an unexpected error. If retrying still fails, submit a bug ticket with the request ID.",
  },
  api_error_storage_full: {
    zh: "目标磁盘空间已满，请清理可用空间后重试。",
    en: "The destination drive is full. Free up disk space and retry.",
  },
  api_error_file_in_use: {
    zh: "目标文件正被其他程序占用，请先关闭相关程序（如切片软件）后重试。",
    en: "The file is currently open in another app (such as a slicer). Close it and retry.",
  },
  api_error_file_permission: {
    zh: "目标目录没有写入权限，请更换保存位置或检查文件夹权限后重试。",
    en: "No write access to the destination folder. Choose another location or check folder permissions, then retry.",
  },
  api_error_http_507: {
    zh: "系统可用内存或磁盘空间不足，请释放资源后重试。",
    en: "Available memory or disk space is insufficient. Free up system resources and retry.",
  },
  action_rerun_preview: {
    zh: "重新运行预览",
    en: "Run preview again",
  },
  action_dismiss_diagnostic: {
    zh: "关闭提示",
    en: "Dismiss notice",
  },
  api_field_preview_session: { zh: "预览会话", en: "the preview session" },
  api_field_parameters: { zh: "转换参数", en: "conversion settings" },
  api_validation_field: {
    zh: "此项",
    en: "This field",
  },
  api_validation_required: {
    zh: "请填写{field}。",
    en: "Enter a value for {field}.",
  },
  api_validation_number: {
    zh: "{field}需填写有效数字。",
    en: "Enter a valid number for {field}.",
  },
  api_validation_integer: {
    zh: "{field}需填写整数。",
    en: "Enter a whole number for {field}.",
  },
  api_validation_choice: {
    zh: "请为{field}选择有效选项。",
    en: "Select a valid option for {field}.",
  },
  api_validation_greater_than: {
    zh: "{field}必须大于 {limit}。",
    en: "{field} must be greater than {limit}.",
  },
  api_validation_greater_than_equal: {
    zh: "{field}不能小于 {limit}。",
    en: "{field} must be at least {limit}.",
  },
  api_validation_less_than: {
    zh: "{field}必须小于 {limit}。",
    en: "{field} must be less than {limit}.",
  },
  api_validation_less_than_equal: {
    zh: "{field}不能超过 {limit}。",
    en: "{field} must be at most {limit}.",
  },
  api_validation_invalid: {
    zh: "请检查{field}的输入值。",
    en: "Check the value entered for {field}.",
  },
  api_error_source_reupload: {
    zh: "原图缓存已失效，请重新选择图片并运行预览。",
    en: "The source image cache expired. Select the image again and run preview.",
  },
  api_error_lut_reselect: {
    zh: "所选颜色数据已失效，请重新选择 LUT 或耗材后运行预览。",
    en: "The selected color data expired. Reselect the LUT or materials and run preview.",
  },
  api_error_surface_source: {
    zh: "覆面模型缓存已失效，请重新导入模型并选择贴合表面。",
    en: "The surface model cache expired. Re-upload the model and select a target surface.",
  },
  api_error_surface_selection: {
    zh: "模型贴合面状态已失效，请重新选择目标表面后运行预览。",
    en: "The selected model surface expired. Select the target surface again and run preview.",
  },
  api_error_colorchecker_unavailable: {
    zh: "色卡校正组件当前不可用，请检查运行环境安装后重试。",
    en: "The ColorChecker component is unavailable. Check the runtime installation and retry.",
  },
  api_stage_preview: {
    zh: "图片预览",
    en: "Image preview",
  },
  api_stage_export: {
    zh: "3MF 导出",
    en: "3MF export",
  },
  api_stage_crop: {
    zh: "图片裁剪",
    en: "Image cropping",
  },
  api_stage_bed_preview: {
    zh: "热床预览",
    en: "Print bed preview",
  },
  api_stage_large_format: {
    zh: "大幅面分块导出",
    en: "Tiled export",
  },
  api_stage_puzzle: {
    zh: "拼图处理",
    en: "Puzzle processing",
  },
  api_stage_model_surface: {
    zh: "模型覆面",
    en: "Model surface processing",
  },
  api_stage_batch: {
    zh: "批量转换",
    en: "Batch conversion",
  },
  api_stage_layer_images: {
    zh: "分层预览",
    en: "Layer preview",
  },
  api_stage_preview_3d: {
    zh: "3D 预览",
    en: "3D preview",
  },
  api_stage_preflight: {
    zh: "导出预检",
    en: "Export preflight",
  },
  api_stage_settings: {
    zh: "保存设置",
    en: "Saving settings",
  },
  api_stage_material_sync: {
    zh: "耗材同步",
    en: "Material sync",
  },
  api_stage_system: {
    zh: "系统操作",
    en: "System operation",
  },
  api_stage_extractor: { zh: "色卡提取", en: "Color extraction" },
  api_stage_calibration: { zh: "耗材校准", en: "Material calibration" },
  api_stage_lut: { zh: "色表处理", en: "LUT processing" },
  api_stage_vectorizer: { zh: "图像转矢量", en: "Vectorization" },
  api_stage_five_color: { zh: "五色扩展", en: "Five-color processing" },
  api_stage_slicer: { zh: "打开切片软件", en: "Opening slicer" },
  api_stage_feedback: { zh: "提交问题工单", en: "Ticket submission" },
  api_stage_project: { zh: "工程读写", en: "Project processing" },
  api_error_processing_timeout: {
    zh: "处理耗时过长已超时。请重试，或适当调小目标尺寸与分辨率。",
    en: "Processing timed out. Retry, or reduce the target size and resolution.",
  },
  api_error_worker_unavailable: {
    zh: "处理服务意外中断，请重新执行当前操作。",
    en: "Processing stopped unexpectedly. Run the operation again.",
  },
  api_error_core_dependency: {
    zh: "当前功能所需的本地计算组件不可用。请重启应用、检查安装是否完整，或关闭该高级选项后重试。",
    en: "A required local processing component is unavailable. Restart the app, verify the installation, or turn off this advanced option and try again.",
  },
  api_stage_workshop: { zh: "创意工坊", en: "Workshop" },
  api_stage_api: {
    zh: "请求处理",
    en: "Request processing",
  },
  api_error_preview_cache_insufficient_storage: {
    zh: "预览缓存所在磁盘空间不足。请在该磁盘释放空间后重试。",
    en: "There is not enough disk space for the preview cache. Free up space on the drive that stores temporary files and try again.",
  },
  api_error_preview_cache_short_write: {
    zh: "预览缓存未能写完。请检查临时目录所在磁盘的可用空间、配额及目录的写入权限，然后重试。",
    en: "The preview cache could not be written in full. Check free space, disk quota, and write access to the temporary directory, then try again.",
  },
  api_error_source_image_unreadable: {
    zh: "无法读取这张图片。请确认文件未损坏，并重新导出为 PNG、JPEG 或 WebP 后再上传。",
    en: "The image could not be read. Check that the file is not damaged, then re-export it as PNG, JPEG, or WebP and upload it again.",
  },
  api_error_source_image_too_large: {
    zh: "图片像素尺寸过大，无法安全处理。请缩小图片分辨率后重新上传。",
    en: "The image dimensions are too large to process safely. Reduce the image resolution and upload it again.",
  },
  api_error_source_svg_invalid: {
    zh: "无法解析 SVG 文件。请在设计软件中重新导出有效的 SVG 后再上传。",
    en: "The SVG could not be parsed. Re-export a valid SVG from your design application and upload it again.",
  },
  api_error_source_svg_no_renderable_geometry: {
    zh: "SVG 中没有矢量模式可用的可见填充几何。请显示图稿，将描边和文字转换为填充路径，或切换到“高保真”模式。",
    en: "The SVG has no visible filled geometry supported by Vector mode. Make the artwork visible, convert strokes and text to filled paths, or switch to High-Fidelity mode.",
  },
  api_error_model_surface_empty_geometry: {
    zh: "模型文件不包含三角形几何体。请导出非空的 STL 或 OBJ 后重新上传。",
    en: "The model file does not contain triangle geometry. Export a non-empty STL or OBJ and upload it again.",
  },
  api_error_model_surface_invalid_file: {
    zh: "无法读取模型文件。请确认文件是有效的 STL 或 OBJ 后重新上传。",
    en: "The model file could not be read. Check that it is a valid STL or OBJ and upload it again.",
  },
  api_error_model_surface_mesh_not_watertight: {
    zh: "模型不是闭合实体，无法安全开槽。请先修复网格后重新上传。",
    en: "The model is not a closed solid and cannot be cut safely. Repair the mesh and upload it again.",
  },
  api_error_model_surface_mesh_not_volume: {
    zh: "模型实体方向无效。请修复网格法线后重新上传。",
    en: "The model has invalid solid orientation. Repair its normals and upload it again.",
  },
  api_error_model_surface_thickness_unknown: {
    zh: "无法确定所选表面的厚度。请选择其他表面或修复模型。",
    en: "The selected surface thickness could not be determined. Choose another surface or repair the model.",
  },
  api_error_model_surface_insufficient_thickness: {
    zh: "所选表面太薄，无法容纳当前颜色叠层。请减少层数、降低层高，或选择更厚的表面。",
    en: "The selected surface is too thin for the current colour stack. Use fewer layers, a smaller layer height, or a thicker surface.",
  },
  api_error_model_surface_boolean_failed: {
    zh: "模型覆面开槽计算失败。请提交问题反馈，并附上模型和图片。",
    en: "Model-surface pocket calculation failed. Submit a bug report with the model and artwork attached.",
  },
  api_error_model_surface_artwork_no_overlap: {
    zh: "图案没有覆盖选中的模型表面。请把图案移到表面上，再预览一次。",
    en: "The artwork does not cover the selected model surface. Move it onto the surface and preview again.",
  },
  api_error_model_surface_no_planar_region: {
    zh: "该点击位置无法形成平整或微曲覆面区域。请调大角度/平整度容差，或改点相邻较平的面。",
    en: "No flat or gently curved patch could be formed at this click point. Increase angle/flatness tolerance or click an adjacent flatter face.",
  },
  api_error_model_surface_area_too_small: {
    zh: "选中的覆面区域面积过小，不足以贴图打印。请调大容差或选择更大的表面。",
    en: "The selected patch is too small for surface overlay. Increase tolerance or select a larger face.",
  },
  api_error_model_surface_invalid_face_index: {
    zh: "点击的面片编号超出当前模型范围。请重新载入模型后再点击可见表面。",
    en: "The clicked face index is out of range for this model. Reload the model and click a visible surface again.",
  },
  api_error_model_surface_multi_island_unsupported: {
    zh: "当前单表面覆面暂不支持同时选中多个不连通的同面岛屿，请一次选择一个连通表面。",
    en: "Disconnected multi-island surface selection is not supported in single-surface mode. Select one connected surface at a time.",
  },
  api_error_model_surface_concavity_unsupported: {
    zh: "所选表面凹陷过深，图案将悬空而无法稳固嵌入。请调小角度/平整度容差，或重新选择更平整的表面。",
    en: "The selected surface is too concave for the pattern to embed securely without floating. Reduce the angle/flatness tolerance or select a flatter surface.",
  },
  api_error_model_surface_selection_too_complex: {
    zh: "选区或模型面片过多，超出处理预算。请缩小选区、收紧容差或降低模型网格密度。",
    en: "The selected surface or model exceeds the processing complexity budget. Reduce the selection area, tighten the tolerance, or simplify the mesh.",
  },
  model_surface_restore_reselect_required: {
    zh: "已载入项目模型，但原选区无法唯一对应当前网格，请重新点击选择覆面。",
    en: "The project model was loaded, but the saved surface selection could not be matched safely. Click the model to select a surface again.",
  },
  model_surface_warning_dimensions_look_like_inches: {
    zh: "模型尺寸偏小（可能以英寸为单位导出），请确认毫米比例是否符合预期。",
    en: "Model dimensions look very small and may have been exported in inches. Verify the millimeter scale before printing.",
  },
  model_surface_warning_dimensions_look_too_large_for_mm: {
    zh: "模型尺寸过大（超过 1200 mm），请确认导出单位是否为毫米。",
    en: "Model dimensions exceed 1200 mm and may be scaled incorrectly. Verify that the model was exported in millimeters.",
  },
  model_surface_edges_disabled_high_poly: {
    zh: "模型面数超过 350,000，已自动停用轮廓线以保证交互流畅",
    en: "Feature edges auto-disabled above 350,000 triangles to keep viewport responsive",
  },
  model_surface_recomputing_candidates: {
    zh: "正在按新容差重新分析可选表面...",
    en: "Recomputing selectable surfaces with new tolerance...",
  },
  api_error_http_429: {
    zh: "请求过于频繁，请稍后再试。",
    en: "Too many requests were sent. Please wait and try again.",
  },
  api_error_http_500: {
    zh: "服务器发生内部错误。请稍后重试；如果问题持续，请提交反馈。",
    en: "The server hit an internal error. Try again later, or submit feedback if it keeps happening.",
  },
  api_error_http_500_with_request_id: {
    zh: "服务器发生内部错误。请求 ID：{requestId}。",
    en: "The server hit an internal error. Request ID: {requestId}.",
  },
  api_error_http_502: {
    zh: "处理请求时上游依赖失败。",
    en: "An upstream dependency failed while handling this request.",
  },
  api_error_http_503: {
    zh: "服务器暂时不可用，请稍后再试。",
    en: "Server temporarily unavailable. Please try again later.",
  },
  api_error_http_504: {
    zh: "服务器等待依赖服务时超时。",
    en: "The server timed out waiting for a dependency.",
  },
  export_insufficient_storage: {
    zh: "数据盘 {volume} 空间不足。请清理空间或在启动器迁移数据目录，然后在当前会话重新导出。",
    en: "Data volume {volume} has insufficient space. Free space or move the data directory in Launcher, then retry this export in the current session.",
  },
  export_permission_denied: {
    zh: "无法写入数据盘 {volume}。请检查写入权限或在启动器迁移数据目录，然后重新导出。",
    en: "Cannot write to data volume {volume}. Check write permissions or move the data directory in Launcher, then retry this export.",
  },
  export_file_in_use: {
    zh: "数据盘 {volume} 上的输出文件正被占用。请关闭占用文件的程序，然后重新导出。",
    en: "The output file on {volume} is in use. Close the application using it, then retry this export.",
  },
  export_write_failed: {
    zh: "写入数据盘 {volume} 失败。请检查磁盘连接和输出目录，然后重新导出。",
    en: "Writing to {volume} failed. Check the disk connection and output directory, then retry this export.",
  },
  export_storage_available: { zh: "当前可用 {mib} MiB。", en: "{mib} MiB available." },
  api_error_http_default: {
    zh: "接口请求失败。请重试；如果问题持续，请提交反馈。",
    en: "The API request failed. Try again, or submit feedback if it keeps happening.",
  },
  api_error_http_client_default: {
    zh: "请求未被服务器接受。请检查当前输入、权限或资源是否仍然可用。",
    en: "The server did not accept the request. Check the current input, permissions, or resource availability.",
  },
  api_error_http_server_default: {
    zh: "服务器处理请求时失败。请稍后重试；如果问题持续，请提交反馈。",
    en: "The server failed while handling the request. Try again later, or submit feedback if it keeps happening.",
  },
  api_error_no_response: {
    zh: "请求没有收到服务器响应。请确认 Lumina 后端已启动、网络连接正常，然后重试。",
    en: "The request did not receive a server response. Make sure the Lumina backend is running, check the network connection, and try again.",
  },
  api_error_with_request_id: {
    zh: "{message}请求 ID：{requestId}。",
    en: "{message} Request ID: {requestId}.",
  },
  global_drop_import_aria: {
    zh: "拖拽导入文件",
    en: "Drag to import file",
  },
  global_drop_import_model: {
    zh: "导入模型",
    en: "Import model",
  },
  global_drop_import_image: {
    zh: "导入图片",
    en: "Import image",
  },
  global_drop_import_mixed: {
    zh: "导入模型和图片",
    en: "Import model and image",
  },
  global_drop_import_files: {
    zh: "导入文件",
    en: "Import files",
  },
  global_drop_import_release: {
    zh: "松开鼠标放入当前流程",
    en: "Release to add to this workflow",
  },
  model_surface_enable: {
    zh: "模型贴图",
    en: "Model texture",
  },
  model_surface_enable_hint: {
    zh: "将当前图片贴到上传模型的选中平面，最终导出保持原模型外形尺寸。",
    en: "Place the current artwork on a selected flat model surface while preserving the source model dimensions.",
  },
  model_surface_switch_on: {
    zh: "启用",
    en: "On",
  },
  model_surface_switch_off: {
    zh: "停用",
    en: "Off",
  },
  model_surface_upload_model: {
    zh: "上传模型",
    en: "Upload model",
  },
  model_surface_replace_model: {
    zh: "更换模型",
    en: "Replace model",
  },
  model_surface_drop_zone_upload: {
    zh: "拖拽 STL/OBJ 模型到此处或点击上传",
    en: "Drop an STL/OBJ model here or click to upload",
  },
  model_surface_drop_zone_replace: {
    zh: "拖拽 STL/OBJ 模型到此处或点击更换",
    en: "Drop an STL/OBJ model here or click to replace",
  },
  model_surface_drop_zone_hint: {
    zh: "支持 STL / OBJ；导入后在 3D 预览里旋转模型并选择贴图平面。",
    en: "Supports STL / OBJ. After import, rotate the model and pick the target face in the 3D preview.",
  },
  model_surface_clear_model: {
    zh: "清除",
    en: "Clear",
  },
  model_surface_model_file: {
    zh: "模型",
    en: "Model",
  },
  model_surface_model_size: {
    zh: "尺寸",
    en: "Size",
  },
  model_surface_status: {
    zh: "状态",
    en: "Status",
  },
  model_surface_status_uploading: {
    zh: "上传中",
    en: "Uploading",
  },
  model_surface_status_selecting: {
    zh: "选面中",
    en: "Selecting",
  },
  model_surface_status_analysis_failed: {
    zh: "模型分析失败",
    en: "Model analysis failed",
  },
  model_surface_status_selected: {
    zh: "已选面",
    en: "Surface selected",
  },
  model_surface_status_select_face: {
    zh: "右侧点选面",
    en: "Pick a face on the right",
  },
  model_surface_selected_size: {
    zh: "选面",
    en: "Surface",
  },
  model_surface_selected_faces: {
    zh: "面片",
    en: "Faces",
  },
  model_surface_fit: {
    zh: "自适应",
    en: "Fit",
  },
  model_surface_fit_hint: {
    zh: "让图片按选中面的边界自适应覆盖，模型尺寸和厚度保持不变。",
    en: "Fit the artwork to the selected surface bounds without changing model size or thickness.",
  },
  model_surface_mode_edge: {
    zh: "铺满",
    en: "Edge",
  },
  model_surface_mode_edge_hint: {
    zh: "让贴图覆盖到选中面的外轮廓和孔洞边缘。",
    en: "Extend the artwork to the selected surface outline and hole edges.",
  },
  model_surface_mode_inset: {
    zh: "内缩",
    en: "Inset",
  },
  model_surface_mode_inset_hint: {
    zh: "按设定距离从选中面的边缘向内退让。",
    en: "Keep the artwork inside the selected surface edges by the specified distance.",
  },
  model_surface_edge_mode: {
    zh: "贴图边界模式",
    en: "Texture edge mode",
  },
  model_surface_scale: {
    zh: "贴图缩放",
    en: "Artwork scale",
  },
  model_surface_offset_x: {
    zh: "水平偏移",
    en: "Offset X",
  },
  model_surface_offset_y: {
    zh: "垂直偏移",
    en: "Offset Y",
  },
  model_surface_rotation: {
    zh: "旋转",
    en: "Rotation",
  },
  model_surface_inset: {
    zh: "内缩距离",
    en: "Inset",
  },
  model_surface_inset_hint: {
    zh: "设置贴图与选中面边缘之间的退让距离，单位为毫米。",
    en: "Set the clearance between the artwork and selected surface edges in millimetres.",
  },
  model_surface_error_select_first: {
    zh: "请先上传模型并在右侧 3D 预览中选择一个平面。",
    en: "Upload a model and select a flat surface in the 3D preview first.",
  },
  model_surface_error_upload_first: {
    zh: "请先上传模型。",
    en: "Upload a model first.",
  },
  model_surface_upload_failed: {
    zh: "模型上传失败",
    en: "Model upload failed",
  },
  model_surface_select_failed: {
    zh: "选面失败",
    en: "Surface selection failed",
  },
  model_surface_viewer_loading: {
    zh: "模型加载中",
    en: "Loading model",
  },
  model_surface_loading_analysis: {
    zh: "模型上传与平面分析中",
    en: "Uploading and analyzing model surfaces",
  },
  model_surface_viewer_load_failed: {
    zh: "模型预览加载失败",
    en: "Model preview failed to load",
  },
  model_surface_tool_select: {
    zh: "选择平面",
    en: "Select surface",
  },
  model_surface_tool_select_hint: {
    zh: "在模型上点选要贴图的平面，默认按平面组选择并过滤小倒角。",
    en: "Pick the model face for artwork, using grouped planes by default and filtering small bevels.",
  },
  model_surface_tool_reselect: {
    zh: "重选面",
    en: "Reselect",
  },
  model_surface_tool_reselect_hint: {
    zh: "重新选择当前模型的贴图平面。",
    en: "Choose a different texture surface on the current model.",
  },
  model_surface_tool_orbit: {
    zh: "旋转模型",
    en: "Rotate model",
  },
  model_surface_tool_orbit_hint: {
    zh: "围绕模型中心旋转，用 X/Y/Z 数值或彩色旋转环调整朝向。",
    en: "Rotate around the model center with X/Y/Z inputs or colored rotation rings.",
  },
  model_surface_tool_move: {
    zh: "移动贴图",
    en: "Move artwork",
  },
  model_surface_tool_move_hint: {
    zh: "在选中平面内拖动贴图位置。",
    en: "Move the artwork across the selected surface.",
  },
  model_surface_tool_rotate: {
    zh: "旋转贴图",
    en: "Rotate artwork",
  },
  model_surface_tool_rotate_hint: {
    zh: "围绕选中平面中心旋转贴图。",
    en: "Rotate the artwork around the selected surface center.",
  },
  model_surface_tool_scale: {
    zh: "缩放贴图",
    en: "Scale artwork",
  },
  model_surface_tool_scale_hint: {
    zh: "缩放贴图覆盖范围，不改变模型厚度和外形尺寸。",
    en: "Scale the artwork coverage without changing model thickness or outer dimensions.",
  },
  model_surface_toolbar_group: {
    zh: "模型贴图工具组",
    en: "Model texture tool groups",
  },
  model_surface_toolbar_title: {
    zh: "贴图工具",
    en: "Texture tools",
  },
  model_surface_toolbar_drag: {
    zh: "拖动贴图工具条",
    en: "Drag texture toolbar",
  },
  model_surface_toolbar_drag_hint: {
    zh: "拖动后会吸附到视口边缘或角落，避免遮挡模型。",
    en: "Drag to snap the toolbar to a viewport edge or corner so it does not cover the model.",
  },
  model_surface_toolbar_collapse: {
    zh: "收起贴图工具条",
    en: "Collapse texture toolbar",
  },
  model_surface_toolbar_collapse_hint: {
    zh: "收起二级工具，只保留一个可拖动入口。",
    en: "Collapse the secondary tools and keep a small draggable entry.",
  },
  model_surface_toolbar_expand: {
    zh: "展开贴图工具条",
    en: "Expand texture toolbar",
  },
  model_surface_toolbar_expand_hint: {
    zh: "展开模型操作、贴图编辑和视图工具。",
    en: "Expand model, artwork, and view tools.",
  },
  model_surface_toolbar_secondary: {
    zh: "模型贴图二级工具栏",
    en: "Model texture secondary toolbar",
  },
  model_surface_toolbar_model: {
    zh: "模型操作",
    en: "Model",
  },
  model_surface_toolbar_artwork: {
    zh: "贴图编辑",
    en: "Artwork",
  },
  model_surface_toolbar_view: {
    zh: "视图",
    en: "View",
  },
  model_surface_view_reverse: {
    zh: "反向查看",
    en: "Reverse view",
  },
  model_surface_view_reverse_hint: {
    zh: "从选中平面的背面正向查看，不加入额外透视倾斜。",
    en: "View the selected surface from the opposite side without extra perspective tilt.",
  },
  model_surface_view_cube: {
    zh: "视图立方体",
    en: "View cube",
  },
  model_surface_view_cube_face_hint: {
    zh: "切换到对应正交视图，只移动相机，不改变模型旋转。",
    en: "Switch to the matching orthographic view. This moves the camera without changing model rotation.",
  },
  model_surface_view_cube_edge_hint: {
    zh: "切换到两面之间的斜向视图，只移动相机。",
    en: "Switch to the angled view between two faces. This only moves the camera.",
  },
  model_surface_view_cube_corner_hint: {
    zh: "切换到等轴测视图，只移动相机。",
    en: "Switch to an isometric view. This only moves the camera.",
  },
  model_surface_axis_gizmo: {
    zh: "坐标轴指示器",
    en: "Axis gizmo",
  },
  model_surface_view_default: {
    zh: "默认视图",
    en: "Default view",
  },
  model_surface_view_default_hint: {
    zh: "回到适合查看模型和热床的默认视角。",
    en: "Return to the default angle for viewing the model and build plate.",
  },
  model_surface_view_top: {
    zh: "顶部视图",
    en: "Top view",
  },
  model_surface_view_bottom: {
    zh: "底部视图",
    en: "Bottom view",
  },
  model_surface_view_front: {
    zh: "前面视图",
    en: "Front view",
  },
  model_surface_view_back: {
    zh: "后面视图",
    en: "Back view",
  },
  model_surface_view_left: {
    zh: "左面视图",
    en: "Left view",
  },
  model_surface_view_right: {
    zh: "右面视图",
    en: "Right view",
  },
  model_surface_view_edge_right_front: {
    zh: "右前视图",
    en: "Right front view",
  },
  model_surface_view_edge_left_front: {
    zh: "左前视图",
    en: "Left front view",
  },
  model_surface_view_edge_right_back: {
    zh: "右后视图",
    en: "Right back view",
  },
  model_surface_view_edge_left_back: {
    zh: "左后视图",
    en: "Left back view",
  },
  model_surface_view_edge_right_top: {
    zh: "右上视图",
    en: "Right top view",
  },
  model_surface_view_edge_right_bottom: {
    zh: "右下视图",
    en: "Right bottom view",
  },
  model_surface_view_edge_left_top: {
    zh: "左上视图",
    en: "Left top view",
  },
  model_surface_view_edge_left_bottom: {
    zh: "左下视图",
    en: "Left bottom view",
  },
  model_surface_view_edge_front_top: {
    zh: "前上视图",
    en: "Front top view",
  },
  model_surface_view_edge_front_bottom: {
    zh: "前下视图",
    en: "Front bottom view",
  },
  model_surface_view_edge_back_top: {
    zh: "后上视图",
    en: "Back top view",
  },
  model_surface_view_edge_back_bottom: {
    zh: "后下视图",
    en: "Back bottom view",
  },
  model_surface_view_corner_right_front_top: {
    zh: "右前上等轴测视图",
    en: "Right front top isometric view",
  },
  model_surface_view_corner_left_front_top: {
    zh: "左前上等轴测视图",
    en: "Left front top isometric view",
  },
  model_surface_view_corner_right_back_top: {
    zh: "右后上等轴测视图",
    en: "Right back top isometric view",
  },
  model_surface_view_corner_left_back_top: {
    zh: "左后上等轴测视图",
    en: "Left back top isometric view",
  },
  model_surface_view_corner_right_front_bottom: {
    zh: "右前下等轴测视图",
    en: "Right front bottom isometric view",
  },
  model_surface_view_corner_left_front_bottom: {
    zh: "左前下等轴测视图",
    en: "Left front bottom isometric view",
  },
  model_surface_view_corner_right_back_bottom: {
    zh: "右后下等轴测视图",
    en: "Right back bottom isometric view",
  },
  model_surface_view_corner_left_back_bottom: {
    zh: "左后下等轴测视图",
    en: "Left back bottom isometric view",
  },
  model_surface_face_top: {
    zh: "顶部",
    en: "Top",
  },
  model_surface_face_bottom: {
    zh: "底部",
    en: "Bottom",
  },
  model_surface_face_front: {
    zh: "前面",
    en: "Front",
  },
  model_surface_face_back: {
    zh: "后面",
    en: "Back",
  },
  model_surface_face_left: {
    zh: "左面",
    en: "Left",
  },
  model_surface_face_right: {
    zh: "右面",
    en: "Right",
  },
  model_surface_fit_view: {
    zh: "适配视图",
    en: "Fit view",
  },
  model_surface_fit_view_hint: {
    zh: "让相机适配当前模型或选中区域。",
    en: "Fit the camera to the current model or selected area.",
  },
  model_surface_display_options: {
    zh: "显示选项",
    en: "Display options",
  },
  model_surface_display_navigator: {
    zh: "3D 导航器",
    en: "3D navigator",
  },
  model_surface_display_navigator_hint: {
    zh: "显示或隐藏左下角视图立方体和导航控件。",
    en: "Show or hide the lower-left view cube and navigation controls.",
  },
  model_surface_display_zoom: {
    zh: "缩放按钮",
    en: "Zoom button",
  },
  model_surface_display_zoom_hint: {
    zh: "显示或隐藏适配视图按钮。",
    en: "Show or hide the fit-view button.",
  },
  model_surface_display_axes: {
    zh: "坐标轴",
    en: "Axes",
  },
  model_surface_display_axes_hint: {
    zh: "显示或隐藏场景坐标轴指示。",
    en: "Show or hide the scene axis indicator.",
  },
  model_surface_display_grid: {
    zh: "网格线",
    en: "Grid",
  },
  model_surface_display_grid_hint: {
    zh: "显示或隐藏热床网格线。",
    en: "Show or hide the build-plate grid.",
  },
  model_surface_display_labels: {
    zh: "标签",
    en: "Labels",
  },
  model_surface_display_labels_hint: {
    zh: "显示或隐藏视图立方体和坐标轴标签。",
    en: "Show or hide view cube and axis labels.",
  },
  model_surface_display_feature_edges: {
    zh: "特征轮廓线",
    en: "Feature Edges",
  },
  model_surface_display_feature_edges_hint: {
    zh: "显示或隐藏模型的棱边与面界轮廓线，便于分辨各个面片与倒角结构。",
    en: "Show or hide crease and feature edge outlines to distinguish faces and chamfers.",
  },
  model_surface_rotate_axis_x: {
    zh: "X 轴旋转",
    en: "Rotate around X",
  },
  model_surface_rotate_axis_y: {
    zh: "Y 轴旋转",
    en: "Rotate around Y",
  },
  model_surface_rotate_axis_z: {
    zh: "Z 轴旋转",
    en: "Rotate around Z",
  },
  model_surface_rotation_x: {
    zh: "X 角度",
    en: "X angle",
  },
  model_surface_rotation_y: {
    zh: "Y 角度",
    en: "Y angle",
  },
  model_surface_rotation_z: {
    zh: "Z 角度",
    en: "Z angle",
  },
  model_surface_world_coordinates: {
    zh: "世界坐标",
    en: "World coordinates",
  },
  model_surface_rotation_panel_drag: {
    zh: "拖动旋转窗口",
    en: "Drag rotation panel",
  },
  model_surface_rotation_panel_drag_hint: {
    zh: "拖动后会吸附到视口边缘或角落，避开模型和贴图。",
    en: "Drag to snap the rotation panel to a viewport edge or corner, away from the model and artwork.",
  },
  model_surface_rotation_relative: {
    zh: "旋转（相对）",
    en: "Rotate (relative)",
  },
  model_surface_rotation_absolute: {
    zh: "旋转（绝对）",
    en: "Rotate (absolute)",
  },
  model_surface_rotation_relative_input_hint: {
    zh: "输入本次相对增量，适合临时微调当前模型朝向。",
    en: "Enter a relative delta for this edit, useful for fine-tuning the current model orientation.",
  },
  model_surface_rotation_absolute_input_hint: {
    zh: "输入模型绕对应轴的绝对角度，数值会直接更新 3D 模型朝向。",
    en: "Enter the model's absolute angle around the selected axis; the 3D model updates directly.",
  },
  model_surface_rotation_relative_x: {
    zh: "X 相对旋转",
    en: "X relative rotation",
  },
  model_surface_rotation_relative_y: {
    zh: "Y 相对旋转",
    en: "Y relative rotation",
  },
  model_surface_rotation_relative_z: {
    zh: "Z 相对旋转",
    en: "Z relative rotation",
  },
  model_surface_rotation_absolute_x: {
    zh: "X 绝对旋转",
    en: "X absolute rotation",
  },
  model_surface_rotation_absolute_y: {
    zh: "Y 绝对旋转",
    en: "Y absolute rotation",
  },
  model_surface_rotation_absolute_z: {
    zh: "Z 绝对旋转",
    en: "Z absolute rotation",
  },
  model_surface_rotation_angle_readout: {
    zh: "旋转角度读数",
    en: "Rotation angle readout",
  },
  model_surface_rotate_90: {
    zh: "90°",
    en: "90°",
  },
  model_surface_rotation_reset: {
    zh: "重置旋转",
    en: "Reset rotation",
  },
  model_surface_rotation_reset_relative: {
    zh: "回到打开时",
    en: "Reset to open",
  },
  model_surface_rotation_reset_relative_hint: {
    zh: "恢复到打开旋转窗口时的模型角度。",
    en: "Restore the model angle from when this rotation panel was opened.",
  },
  model_surface_rotation_reset_zero: {
    zh: "归零",
    en: "Reset to zero",
  },
  model_surface_rotation_reset_zero_hint: {
    zh: "清除所有模型旋转，让模型回到零度朝向。",
    en: "Clear all model rotation and return the model to zero-degree orientation.",
  },
  model_surface_rotation_done: {
    zh: "完成",
    en: "Done",
  },
  model_surface_rotation_done_hint: {
    zh: "关闭旋转窗口并保留当前模型朝向。",
    en: "Close the rotation panel and keep the current model orientation.",
  },
  model_surface_rotation_quick: {
    zh: "快捷旋转",
    en: "Quick rotate",
  },
  model_surface_rotation_quick_hint: {
    zh: "按 90° 增量快速旋转模型，适合像切片软件一样快速摆正朝向。",
    en: "Rotate the model in 90° increments for slicer-style quick orientation changes.",
  },
  model_surface_rotation_step_90: {
    zh: "+90°",
    en: "+90°",
  },
  model_surface_rotation_step_minus_90: {
    zh: "-90°",
    en: "-90°",
  },
  model_surface_rotation_quick_x_positive: {
    zh: "X 快速旋转 +90°",
    en: "Quick rotate X +90°",
  },
  model_surface_rotation_quick_x_negative: {
    zh: "X 快速旋转 -90°",
    en: "Quick rotate X -90°",
  },
  model_surface_rotation_quick_y_positive: {
    zh: "Y 快速旋转 +90°",
    en: "Quick rotate Y +90°",
  },
  model_surface_rotation_quick_y_negative: {
    zh: "Y 快速旋转 -90°",
    en: "Quick rotate Y -90°",
  },
  model_surface_rotation_quick_z_positive: {
    zh: "Z 快速旋转 +90°",
    en: "Quick rotate Z +90°",
  },
  model_surface_rotation_quick_z_negative: {
    zh: "Z 快速旋转 -90°",
    en: "Quick rotate Z -90°",
  },
  model_surface_artwork_rotation_panel: {
    zh: "贴图旋转",
    en: "Artwork rotation",
  },
  model_surface_artwork_rotation_relative: {
    zh: "贴图相对旋转",
    en: "Artwork relative rotation",
  },
  model_surface_artwork_rotation_angle: {
    zh: "贴图旋转角度",
    en: "Artwork rotation angle",
  },
  model_surface_artwork_rotation_relative_hint: {
    zh: "输入相对变化量，正数顺时针、负数逆时针。",
    en: "Enter a relative delta; positive rotates clockwise and negative counterclockwise.",
  },
  model_surface_artwork_rotation_angle_hint: {
    zh: "输入贴图在所选平面内的绝对旋转角度。",
    en: "Enter the artwork's absolute rotation angle within the selected plane.",
  },
  model_surface_artwork_rotation_quick_hint: {
    zh: "按 90° 增量快速旋转贴图。",
    en: "Rotate the artwork in 90° increments.",
  },
  model_surface_artwork_rotation_minus_90: {
    zh: "贴图逆时针旋转 90°",
    en: "Rotate artwork 90° counterclockwise",
  },
  model_surface_artwork_rotation_plus_90: {
    zh: "贴图顺时针旋转 90°",
    en: "Rotate artwork 90° clockwise",
  },
  model_surface_artwork_rotation_reset_open: {
    zh: "回到打开时",
    en: "Reset to open",
  },
  model_surface_artwork_rotation_reset_open_hint: {
    zh: "恢复到打开贴图旋转工具时的角度。",
    en: "Restore the artwork angle from when the rotation tool was opened.",
  },
  model_surface_artwork_rotation_reset_zero: {
    zh: "贴图旋转归零",
    en: "Reset artwork rotation",
  },
  model_surface_artwork_rotation_reset_zero_hint: {
    zh: "清除贴图旋转，让图片回到零度。",
    en: "Clear artwork rotation and return the image to zero degrees.",
  },
  model_surface_artwork_rotation_done: {
    zh: "完成贴图旋转",
    en: "Finish artwork rotation",
  },
  model_surface_artwork_rotation_done_hint: {
    zh: "关闭旋转辅助并保留当前贴图角度。",
    en: "Close the rotation aids and keep the current artwork angle.",
  },
  model_surface_candidate_select: {
    zh: "选择候选平面",
    en: "Select candidate surface",
  },
  model_surface_candidate_readout: {
    zh: "候选平面读数",
    en: "Candidate surface readout",
  },
  model_surface_candidate_hover: {
    zh: "候选平面",
    en: "Candidate surface",
  },
  model_surface_selection_panel: {
    zh: "选择贴图平面",
    en: "Select texture surface",
  },
  model_surface_selection_mode: {
    zh: "模式",
    en: "Mode",
  },
  model_surface_selection_mode_grouped: {
    zh: "平面组",
    en: "Plane groups",
  },
  model_surface_selection_mode_triangle: {
    zh: "三角面",
    en: "Triangular facet",
  },
  model_surface_selection_mode_grouped_action: {
    zh: "选择平面组模式",
    en: "Select plane group mode",
  },
  model_surface_selection_mode_grouped_hint: {
    zh: "把共面的三角面作为一个平面组选择，适合洞洞板这种平面模型。",
    en: "Select coplanar triangles as one plane group, which fits flat pegboard-style models.",
  },
  model_surface_selection_mode_triangle_action: {
    zh: "选择三角面模式",
    en: "Select triangular facet mode",
  },
  model_surface_selection_mode_triangle_hint: {
    zh: "按单个三角面选择，用于检查细小面片或特殊模型。",
    en: "Select individual triangles for inspecting tiny facets or unusual models.",
  },
  model_surface_selection_candidate_unit: {
    zh: "候选平面",
    en: "candidate surfaces",
  },
  model_surface_selection_bevel_filtered: {
    zh: "已过滤小倒角",
    en: "small bevels filtered",
  },
  model_surface_selected_panel: {
    zh: "已选贴图平面",
    en: "Texture surface selected",
  },
  model_surface_selected_short: {
    zh: "已选",
    en: "Selected",
  },
  model_surface_selected_ready: {
    zh: "贴图可调整",
    en: "Artwork adjustable",
  },
  model_surface_artwork_readout: {
    zh: "贴图位置读数",
    en: "Artwork placement readout",
  },
  model_surface_artwork_readout_offset: {
    zh: "偏移",
    en: "Offset",
  },
  model_surface_artwork_readout_rotation: {
    zh: "旋转",
    en: "Rotation",
  },
  model_surface_artwork_readout_scale: {
    zh: "缩放",
    en: "Scale",
  },
  model_surface_selected_waiting_artwork: {
    zh: "等待图片",
    en: "Waiting for artwork",
  },
  model_surface_selected_tools: {
    zh: "移动 / 旋转 / 缩放",
    en: "Move / rotate / scale",
  },
  model_surface_selected_upload_hint: {
    zh: "上传图片后可调整贴图",
    en: "Upload artwork to adjust placement",
  },
  model_surface_edit_overlay: {
    zh: "继续调整贴图",
    en: "Adjust texture",
  },
  model_surface_adjust_in_viewer: {
    zh: "请在右侧 3D 预览中旋转模型、选择或重选面；选好后再移动、旋转或缩放贴图。",
    en: "Rotate the model and select or reselect a surface in the 3D preview, then move, rotate, or scale the artwork.",
  },
  model_surface_tolerance_section: {
    zh: "选面容差设置",
    en: "Surface Selection Tolerance",
  },
  model_surface_angle_tolerance: {
    zh: "角度容差",
    en: "Angle tolerance",
  },
  model_surface_angle_tolerance_hint: {
    zh: "允许合并到同一覆面区域的最大法线夹角。调大可兼容带法线抖动或微曲面的模型。",
    en: "Maximum normal angle difference merged into one surface patch. Increase for noisy or gently curved meshes.",
  },
  model_surface_plane_tolerance: {
    zh: "平整度容差",
    en: "Flatness tolerance",
  },
  model_surface_plane_tolerance_hint: {
    zh: "允许顶点偏离拟合平面的最大距离（毫米）。调大可兼容轻微翘曲或导角过渡面。",
    en: "Maximum vertex offset from the fitted plane in mm. Increase for slight camber or export noise.",
  },
  model_surface_tolerance_reset: {
    zh: "恢复默认",
    en: "Reset defaults",
  },
  model_surface_cleanup_repaired: {
    zh: "已自动修复网格拓扑",
    en: "Mesh topology auto-repaired",
  },
  bug_report_issue_guide: {
    zh: "先搜索相似问题。新建 Issue 时，请写明复现步骤、预期结果和实际情况。",
    en: "Search GitHub Issues for similar reports. When opening an issue, describe the steps to reproduce it, what you expected and what happened.",
  },
  bug_report_issue_privacy: {
    zh: "反馈上传已关闭。可在本地生成脱敏诊断包，只包含版本、当前页面、近期操作类型和 HTTP 状态码。Issue 公开可见，请检查后再自行附上 ZIP。",
    en: "Uploads are disabled. The optional local ZIP contains only the version, current tab, recent action types and HTTP status codes. Issues are public. Review the ZIP before attaching it yourself.",
  },
  bug_report_issue_preview: { zh: "预览诊断包内容", en: "Preview diagnostics" },
  bug_report_issue_download: { zh: "下载脱敏诊断包", en: "Download redacted ZIP" },
  bug_report_issue_open: { zh: "前往 GitHub Issues", en: "Open GitHub Issues" },
  bug_report_issue_download_failed: {
    zh: "下载失败，请重试或从预览中复制诊断信息。",
    en: "Download failed. Try again or copy the diagnostics from the preview.",
  },
  bug_report_success_dump_path_label: {
    zh: "本地路径",
    en: "Local path",
  },
  bug_report_validation_description_truncated: {
    zh: "问题描述已截断到 10000 个字符。",
    en: "The description was truncated to 10,000 characters.",
  },
  bug_report_validation_screenshot_size: {
    zh: "截图不能超过 5 MB。",
    en: "Screenshot must be no larger than 5 MB.",
  },
  lang_btn_zh: {
    zh: "🌐 中文",
    en: "🌐 中文",
  },
  lang_btn_en: {
    zh: "🌐 English",
    en: "🌐 English",
  },
  stats_calibrations: {
    zh: "校准板",
    en: "Calibrations",
  },
  stats_extractions: {
    zh: "颜色提取",
    en: "Extractions",
  },
  stats_conversions: {
    zh: "模型转换",
    en: "Conversions",
  },
  tab_about: {
    zh: "ℹ️ 关于",
    en: "ℹ️ About",
  },
  conv_title: {
    zh: "### 第一步：转换图像",
    en: "### Step 1: Convert Image",
  },
  conv_desc: {
    zh: "**两种建模模式**：高保真（RLE无缝拼接）、像素艺术（方块风格）\n\n**流程**: 上传LUT和图像 → 选择建模模式 → 调整色彩细节 → 预览 → 生成",
    en: "**Two Modeling Modes**: High-Fidelity (RLE seamless) and Pixel Art (blocky style)\n\n**Workflow**: Upload LUT & Image → Select Mode → Adjust Color Detail → Preview → Generate",
  },
  conv_lut_title: {
    zh: "**校准数据**",
    en: "**Calibration Data**",
  },
  conv_lut_dropdown: {
    zh: "选择预设",
    en: "Select Preset",
  },
  conv_lut_info: {
    zh: "从预设库中选择LUT",
    en: "Select from library",
  },
  conv_image_label: {
    zh: "输入图像",
    en: "Input Image",
  },
  crop_title: {
    zh: "图片裁剪",
    en: "Image Crop",
  },
  crop_original_size: {
    zh: "原图尺寸",
    en: "Original size",
  },
  crop_selection_size: {
    zh: "选区尺寸",
    en: "Selection size",
  },
  crop_x: {
    zh: "X 偏移",
    en: "X Offset",
  },
  crop_y: {
    zh: "Y 偏移",
    en: "Y Offset",
  },
  crop_width: {
    zh: "宽度",
    en: "Width",
  },
  crop_height: {
    zh: "高度",
    en: "Height",
  },
  crop_confirm: {
    zh: "确认裁剪",
    en: "Confirm crop",
  },
  conv_color_mode: {
    zh: "色彩模式",
    en: "Color Mode",
  },
  conv_color_mode_cmyw: {
    zh: "CMYW (青/品红/黄)",
    en: "CMYW (Cyan/Magenta/Yellow)",
  },
  conv_color_mode_rybw: {
    zh: "RYBW (红/黄/蓝)",
    en: "RYBW (Red/Yellow/Blue)",
  },
  conv_structure: {
    zh: "结构",
    en: "Structure",
  },
  conv_structure_double: {
    zh: "双面",
    en: "Double-sided",
  },
  conv_structure_single: {
    zh: "单面",
    en: "Single-sided",
  },
  conv_modeling_mode_info: {
    zh: "高保真：RLE无缝拼接，水密模型 | 像素艺术：经典方块美学 | SVG模式：矢量直接转换",
    en: "High-Fidelity: RLE seamless, watertight | Pixel Art: Classic blocky aesthetic | SVG Mode: Direct vector conversion",
  },
  conv_quantize_info: {
    zh: "颜色数量越多细节越丰富，但生成越慢",
    en: "Higher = More detail, Slower",
  },
  conv_auto_color_btn: {
    zh: "自动计算",
    en: "Auto Detect",
  },
  conv_auto_color_calculating: {
    zh: "⏳ 计算中...",
    en: "⏳ Calculating...",
  },
  conv_width: {
    zh: "宽度 (mm)",
    en: "Width (mm)",
  },
  conv_height: {
    zh: "高度 (mm)",
    en: "Height (mm)",
  },
  conv_thickness: {
    zh: "背板 (mm)",
    en: "Backing (mm)",
  },
  conv_backing_color: {
    zh: "底板颜色",
    en: "Backing Color",
  },
  converter_preview_2d_alt: {
    zh: "2D 预览图",
    en: "2D preview image",
  },
  canvas_preview_load_failed: {
    zh: "预览资源加载失败。请重新生成预览或刷新后再试。",
    en: "Preview resource failed to load. Regenerate the preview or refresh and try again.",
  },
  conv_palette_step1: {
    zh: "### 1. 原图颜色（点击预览图）",
    en: "### 1. Original Color (Click Preview)",
  },
  conv_palette_step2: {
    zh: "### 2. 替换为（点击色块）",
    en: "### 2. Replace With (Click Swatch)",
  },
  conv_palette_selected_label: {
    zh: "当前选中",
    en: "Selected",
  },
  conv_palette_replace_label: {
    zh: "将替换为",
    en: "Replace With",
  },
  conv_palette_lut_loading: {
    zh: "⏳ 正在加载 LUT 颜色...",
    en: "⏳ Loading LUT colors...",
  },
  conv_palette_replacements_placeholder: {
    zh: "生成预览后显示替换列表",
    en: "Generate preview to see replacements",
  },
  conv_palette_replacements_label: {
    zh: "已生效的替换",
    en: "Applied Replacements",
  },
  conv_palette_undo_btn: {
    zh: "↩️ 撤销",
    en: "↩️ Undo",
  },
  conv_palette_user_replacements_title: {
    zh: "用户替换",
    en: "User Replacements",
  },
  conv_palette_auto_pairs_title: {
    zh: "自动配准",
    en: "Auto Pairs",
  },
  conv_palette_delete_selected_btn: {
    zh: "删除选中",
    en: "Delete Selected",
  },
  conv_palette_user_empty: {
    zh: "暂无替换",
    en: "No replacements",
  },
  conv_palette_auto_empty: {
    zh: "暂无自动配准",
    en: "No auto pairs",
  },
  conv_loop_enable: {
    zh: "启用挂孔",
    en: "Enable Loop",
  },
  conv_loop_width: {
    zh: "宽度(mm)",
    en: "Width(mm)",
  },
  conv_loop_length: {
    zh: "长度(mm)",
    en: "Length(mm)",
  },
  conv_loop_hole: {
    zh: "孔径(mm)",
    en: "Hole(mm)",
  },
  conv_loop_angle: {
    zh: "旋转角度°",
    en: "Rotation°",
  },
  conv_loop_info: {
    zh: "挂孔位置",
    en: "Loop Position",
  },
  conv_outline_section: {
    zh: "##### 外轮廓设置",
    en: "##### Outline Settings",
  },
  conv_outline_enable: {
    zh: "启用外轮廓",
    en: "Enable Outline",
  },
  conv_outline_width: {
    zh: "外轮廓厚度(mm)",
    en: "Outline Width(mm)",
  },
  conv_cloisonne_section: {
    zh: "##### 掐丝珐琅特效",
    en: "##### Cloisonné Effect",
  },
  conv_cloisonne_enable: {
    zh: "启用掐丝珐琅",
    en: "Enable Cloisonné",
  },
  conv_cloisonne_wire_width: {
    zh: "丝线宽度(mm)",
    en: "Wire Width(mm)",
  },
  conv_cloisonne_wire_height: {
    zh: "丝线高度(mm)",
    en: "Wire Height(mm)",
  },
  conv_cloisonne_wire_color: {
    zh: "丝线颜色槽位",
    en: "Wire Color Slot",
  },
  conv_free_color_btn: {
    zh: "标记为自由色",
    en: "Mark as Free Color",
  },
  conv_free_color_clear_btn: {
    zh: "清除自由色",
    en: "Clear Free Colors",
  },
  conv_free_color_label: {
    zh: "自由色",
    en: "Free Colors",
  },
  conv_coating_section: {
    zh: "##### 透明镀层",
    en: "##### Transparent Coating",
  },
  conv_coating_enable: {
    zh: "启用透明镀层",
    en: "Enable Transparent Coating",
  },
  conv_coating_height: {
    zh: "透明镀层厚度(mm)",
    en: "Transparent Coating Height(mm)",
  },
  conv_status: {
    zh: "状态",
    en: "Status",
  },
  conv_download_file: {
    zh: "3MF文件",
    en: "3MF File",
  },
  cal_title: {
    zh: "生成校准板",
    en: "Generate Calibration Board",
  },
  ext_title: {
    zh: "提取颜色数据",
    en: "Extract Color Data",
  },
  ext_desc: {
    zh: "拍摄打印好的校准板照片，提取真实的色彩数据生成 LUT 文件。",
    en: "Take a photo of your printed calibration board to extract real color data.",
  },
  ext_photo: {
    zh: "校准板照片",
    en: "Calibration Photo",
  },
  ext_status: {
    zh: "状态",
    en: "Status",
  },
  ext_marked: {
    zh: "标记图",
    en: "Marked",
  },
  ext_click_cell: {
    zh: "点击左侧色块查看...",
    en: "Click cell on left...",
  },
  ext_override: {
    zh: "替换颜色",
    en: "Override Color",
  },
  ext_download_npy: {
    zh: "下载 .npy",
    en: "Download .npy",
  },
  viewer_fullscreen: {
    zh: "全屏",
    en: "Fullscreen",
  },
  viewer_exit_fullscreen: {
    zh: "退出全屏",
    en: "Exit Fullscreen",
  },
  viewer_screenshot: {
    zh: "截图",
    en: "Screenshot",
  },
  viewer_diagnostics_toggle: {
    zh: "3D 诊断",
    en: "Diagnostics",
  },
  viewer_diagnostics_title: {
    zh: "3D 诊断",
    en: "3D Diagnostics",
  },
  viewer_diagnostics_source: {
    zh: "来源",
    en: "Source",
  },
  viewer_diagnostics_source_generate: {
    zh: "生成 GLB",
    en: "Generated GLB",
  },
  viewer_diagnostics_source_preview: {
    zh: "预览 GLB",
    en: "Preview GLB",
  },
  viewer_diagnostics_source_idle: {
    zh: "空闲画布",
    en: "Idle Canvas",
  },
  viewer_diagnostics_fps: {
    zh: "FPS",
    en: "FPS",
  },
  viewer_diagnostics_frame_time: {
    zh: "帧时间",
    en: "Frame Time",
  },
  viewer_diagnostics_js_heap: {
    zh: "JS 堆",
    en: "JS Heap",
  },
  viewer_diagnostics_js_heap_unavailable: {
    zh: "不可用",
    en: "Unavailable",
  },
  viewer_diagnostics_geometries: {
    zh: "几何体",
    en: "Geometries",
  },
  viewer_diagnostics_textures: {
    zh: "纹理",
    en: "Textures",
  },
  viewer_diagnostics_programs: {
    zh: "Programs",
    en: "Programs",
  },
  viewer_diagnostics_draw_calls: {
    zh: "调用数",
    en: "Draw Calls",
  },
  viewer_diagnostics_triangles: {
    zh: "三角面",
    en: "Triangles",
  },
  viewer_diagnostics_canvas: {
    zh: "画布",
    en: "Canvas",
  },
  viewer_performance_toggle: {
    zh: "性能统计",
    en: "Performance",
  },
  viewer_performance_title: {
    zh: "性能统计",
    en: "Performance Stats",
  },
  viewer_performance_empty: {
    zh: "暂无性能数据",
    en: "No performance data yet",
  },
  viewer_performance_preview_title: {
    zh: "预览生成",
    en: "Preview Generation",
  },
  viewer_performance_generate_title: {
    zh: "模型生成",
    en: "Model Generation",
  },
  viewer_performance_total: {
    zh: "总耗时",
    en: "Total",
  },
  viewer_performance_upload: {
    zh: "上传处理",
    en: "Upload",
  },
  viewer_performance_worker: {
    zh: "核心计算",
    en: "Worker",
  },
  viewer_performance_pickle_load: {
    zh: "缓存读取",
    en: "Cache Load",
  },
  viewer_performance_segmented_glb: {
    zh: "预览 GLB",
    en: "Preview GLB",
  },
  viewer_performance_palette: {
    zh: "调色板",
    en: "Palette",
  },
  viewer_performance_overhead: {
    zh: "接口开销",
    en: "API Overhead",
  },
  viewer_hover_magnifier: {
    zh: "放大镜",
    en: "Magnifier",
  },
  viewer_hover_toggle_group: {
    zh: "悬停显示",
    en: "Hover Display",
  },
  viewer_hover_toggle_magnifier: {
    zh: "放大镜",
    en: "Magnifier",
  },
  viewer_hover_toggle_layers: {
    zh: "分层颜色",
    en: "Layer Colors",
  },
  viewer_hover_pixel: {
    zh: "像素坐标",
    en: "Pixel",
  },
  viewer_hover_surface_color: {
    zh: "预测颜色",
    en: "Predicted Color",
  },
  viewer_hover_layers_title: {
    zh: "分层颜色",
    en: "Layer Colors",
  },
  viewer_hover_loading_layers: {
    zh: "正在加载分层颜色...",
    en: "Loading layer colors...",
  },
  viewer_hover_no_layer_data: {
    zh: "暂无分层颜色数据",
    en: "No layer color data",
  },
  layer_faces_viewer_suffix: {
    zh: "这层是观赏面",
    en: "viewing face",
  },
  viewer_hover_transparent: {
    zh: "透明",
    en: "Transparent",
  },
  msg_click_to_place: {
    zh: "点击图片放置挂孔",
    en: "Click to place loop",
  },
  msg_resolution: {
    zh: "分辨率",
    en: "Resolution",
  },
  msg_loop: {
    zh: "挂孔",
    en: "Loop",
  },
  msg_preview_simplified: {
    zh: "ℹ️ 3D预览已简化",
    en: "ℹ️ 3D preview simplified",
  },
  "completion_notification.preview.title": {
    zh: "预览已完成",
    en: "Preview complete",
  },
  "completion_notification.preview.body": {
    zh: "预览已准备好，可以查看。",
    en: "Your preview is ready to inspect.",
  },
  "completion_notification.generation.title": {
    zh: "模型生成已完成",
    en: "Model generation complete",
  },
  "completion_notification.generation.body": {
    zh: "模型已准备好，可以下载或发送到切片软件。",
    en: "Your model is ready to download or send to a slicer.",
  },
  "completion_notification.batch.title": {
    zh: "批量生成已完成",
    en: "Batch generation complete",
  },
  "completion_notification.batch.body": {
    zh: "批量生成结果已准备好。",
    en: "Your batch results are ready.",
  },
  "completion_notification.calibration.title": {
    zh: "校准生成已完成",
    en: "Calibration generation complete",
  },
  "completion_notification.calibration.body": {
    zh: "校准文件已准备好。",
    en: "Your calibration files are ready.",
  },
  palette_count: {
    zh: "共 {count} 种颜色",
    en: "{count} colors in image",
  },
  palette_hint: {
    zh: "点击色块高亮预览",
    en: "Click swatch to highlight in preview",
  },
  palette_tooltip: {
    zh: "点击高亮: {hex} ({pct}%)",
    en: "Click to highlight: {hex} ({pct}%)",
  },
  palette_replaced_with: {
    zh: "替换为 {hex}",
    en: "Replaced with {hex}",
  },
  palette_click_to_select: {
    zh: "点击调色板选择颜色",
    en: "Click palette to select",
  },
  palette_undone: {
    zh: "↩️ 已撤销",
    en: "↩️ Undone",
  },
  palette_mode_select_all: {
    zh: "同颜色全选",
    en: "Same color",
  },
  palette_mode_multi_select: {
    zh: "点选色块",
    en: "Pick blocks",
  },
  palette_mode_brush: {
    zh: "选区画笔",
    en: "Selection brush",
  },
  palette_selected_blocks: {
    zh: "已选 {count} 个色块",
    en: "{count} blocks selected",
  },
  palette_selected_colors: {
    zh: "涉及 {count} 种颜色",
    en: "{count} colors",
  },
  selection_brush_size: {
    zh: "画笔大小",
    en: "Brush size",
  },
  selection_brush_apply: {
    zh: "执行画笔",
    en: "Apply brush",
  },
  selection_brush_clear: {
    zh: "清除笔迹",
    en: "Clear stroke",
  },
  palette_multi_select_count: {
    zh: "已选 {count} 色",
    en: "{count} selected",
  },
  palette_multi_select_region_count: {
    zh: "已选 {count} 个区域",
    en: "{count} regions selected",
  },
  palette_multi_select_click_remove: {
    zh: "点击取消选择",
    en: "Click to deselect",
  },
  merge_enable_label: {
    zh: "启用自动颜色合并 Enable Auto Color Merging",
    en: "Enable Auto Color Merging",
  },
  merge_enable_info: {
    zh: "自动合并低使用率颜色到相近颜色",
    en: "Automatically merge low-usage colors to similar colors",
  },
  merge_threshold_label: {
    zh: "使用率阈值 Usage Threshold (%)",
    en: "Usage Threshold (%)",
  },
  merge_threshold_info: {
    zh: "低于此百分比的颜色将被合并",
    en: "Colors below this percentage will be merged",
  },
  merge_max_distance_label: {
    zh: "最大颜色距离 Max Color Distance (Delta-E)",
    en: "Max Color Distance (Delta-E)",
  },
  merge_max_distance_info: {
    zh: "只合并距离小于此值的颜色",
    en: "Only merge colors with distance below this value",
  },
  merge_revert_btn: {
    zh: "↩️ 恢复原始 Revert",
    en: "↩️ Revert",
  },
  merge_status_reverted: {
    zh: "↩️ 已恢复到原始颜色",
    en: "↩️ Reverted to original colors",
  },
  lut_grid_load_hint: {
    zh: "加载 LUT 后显示可用颜色",
    en: "Load LUT to see available colors",
  },
  lut_grid_count: {
    zh: "共 {count} 种可用颜色",
    en: "{count} available colors",
  },
  lut_grid_search_placeholder: {
    zh: "搜索色号 (如 ff0000)",
    en: "Search hex (e.g. ff0000)",
  },
  lut_grid_search_clear: {
    zh: "清除",
    en: "Clear",
  },
  lut_grid_used: {
    zh: "图中已使用 ({count})",
    en: "Used in image ({count})",
  },
  lut_grid_other: {
    zh: "其他可用颜色 ({count})",
    en: "Other colors ({count})",
  },
  lut_grid_tooltip: {
    zh: "点击选择: {hex}",
    en: "Click to select: {hex}",
  },
  lut_grid_picker_hint: {
    zh: "选一个颜色，自动匹配 LUT 中最接近的物理色",
    en: "Pick a color to find the closest match in LUT",
  },
  lut_grid_picker_btn: {
    zh: "匹配最近色",
    en: "Find Nearest",
  },
  lut_grid_hue_all: {
    zh: "全部",
    en: "All",
  },
  lut_grid_hue_red: {
    zh: "红色系",
    en: "Red",
  },
  lut_grid_hue_orange: {
    zh: "橙色系",
    en: "Orange",
  },
  lut_grid_hue_yellow: {
    zh: "黄色系",
    en: "Yellow",
  },
  lut_grid_hue_green: {
    zh: "绿色系",
    en: "Green",
  },
  lut_grid_hue_cyan: {
    zh: "青色系",
    en: "Cyan",
  },
  lut_grid_hue_blue: {
    zh: "蓝色系",
    en: "Blue",
  },
  lut_grid_hue_purple: {
    zh: "紫色系",
    en: "Purple",
  },
  lut_grid_hue_neutral: {
    zh: "中性色",
    en: "Neutral",
  },
  lut_grid_hue_fav: {
    zh: "收藏",
    en: "Favorites",
  },
  lut_grid_search_hex_placeholder: {
    zh: "输入 Hex 或 RGB 搜索定位 (如 #FF0000 或 255,0,0)",
    en: "Search by Hex or RGB (e.g. #FF0000 or 255,0,0)",
  },
  merge_desc: {
    zh: "将不同色彩模式的LUT色卡合并为一个，获得更丰富的色彩。",
    en: "Merge LUT cards from different color modes into one for richer colors.",
  },
  merge_lut_1_label: {
    zh: "选择LUT 1（主色卡）",
    en: "Select LUT 1 (Primary)",
  },
  merge_lut_2_label: {
    zh: "选择LUT 2（合并色卡）",
    en: "Select LUT 2 (Secondary)",
  },
  merge_secondary_modes: {
    zh: "已选副色卡",
    en: "Selected Secondary LUTs",
  },
  merge_secondary_none: {
    zh: "未选择副色卡",
    en: "No secondary LUTs selected",
  },
  merge_mode_label: {
    zh: "检测到的模式",
    en: "Detected Mode",
  },
  merge_mode_unknown: {
    zh: "未选择",
    en: "Not selected",
  },
  merge_dedup_label: {
    zh: "Delta-E 去重阈值",
    en: "Delta-E Dedup Threshold",
  },
  merge_dedup_info: {
    zh: "值越大去除的相近色越多，0=仅精确去重",
    en: "Higher = remove more similar colors, 0 = exact dedup only",
  },
  merge_status_running: {
    zh: "⏳ 合并中...",
    en: "⏳ Merging...",
  },
  "widget.converter": {
    zh: "图像转换",
    en: "Converter",
  },
  "widget.calibration": {
    zh: "校准板",
    en: "Calibration",
  },
  "widget.extractor": {
    zh: "颜色提取",
    en: "Extractor",
  },
  "widget.lutManager": {
    zh: "LUT 合并",
    en: "LUT Merge",
  },
  "widget.fiveColor": {
    zh: "配方查询",
    en: "Five-Color",
  },
  "widget.basicSettings": {
    zh: "图像导入和基础设置",
    en: "Image Import and Basic Settings",
  },
  "widget.modelSurfaceSettings": {
    zh: "模型贴图",
    en: "Model Texture",
  },
  "widget.advancedSettings": {
    zh: "高级设置",
    en: "Advanced Settings",
  },
  "widget.reliefSettings": {
    zh: "浮雕设置",
    en: "Relief Settings",
  },
  "widget.palettePanel": {
    zh: "调色板",
    en: "Palette",
  },
  "widget.lutColorGrid": {
    zh: "LUT 颜色网格",
    en: "LUT Color Grid",
  },
  "widget.outlineSettings": {
    zh: "外轮廓设置",
    en: "Outline Settings",
  },
  "widget.cloisonneSettings": {
    zh: "掐丝珐琅设置",
    en: "Cloisonné Settings",
  },
  "widget.coatingSettings": {
    zh: "透明镀层设置",
    en: "Transparent Coating Settings",
  },
  "widget.keychainLoop": {
    zh: "挂件环设置",
    en: "Keychain Loop",
  },
  "widget.fridgeMagnetSettings": {
    zh: "冰箱贴磁铁槽",
    en: "Fridge Magnet Settings",
  },
  "widget.puzzleSettings": {
    zh: "拼图设置",
    en: "Puzzle Settings",
  },
  "widget.actionBar": {
    zh: "操作栏",
    en: "Actions",
  },
  "widget.colorWorkstation": {
    zh: "颜色工作站",
    en: "Color Workstation",
  },
  "widget.colorWorkstationHint": {
    zh: "点击打开颜色工作站",
    en: "Click to open Color Workstation",
  },
  fridge_magnet_preset: {
    zh: "官方预设",
    en: "Official Preset",
  },
  fridge_magnet_preset_round_d6x2: {
    zh: "圆形 D6×2 mm",
    en: "Round D6×2 mm",
  },
  fridge_magnet_preset_round_d12x3: {
    zh: "圆形 D12×3 mm",
    en: "Round D12×3 mm",
  },
  fridge_magnet_preset_round_d8x3: {
    zh: "圆形 D8×3 mm",
    en: "Round D8×3 mm",
  },
  fridge_magnet_preset_round_d10x3: {
    zh: "圆形 D10×3 mm",
    en: "Round D10×3 mm",
  },
  fridge_magnet_preset_rect_10x5x1: {
    zh: "矩形 10×5×1 mm",
    en: "Rect 10×5×1 mm",
  },
  fridge_magnet_preset_rect_15x5x2: {
    zh: "矩形 15×5×2 mm",
    en: "Rect 15×5×2 mm",
  },
  fridge_magnet_preset_rect_20x10x2: {
    zh: "矩形 20×10×2 mm",
    en: "Rect 20×10×2 mm",
  },
  color_2d_overlay_title: {
    zh: "颜色工作站",
    en: "Color Workstation",
  },
  color_2d_overlay_close: {
    zh: "关闭",
    en: "Close",
  },
  color_2d_overlay_close_shortcut: {
    zh: "ESC",
    en: "ESC",
  },
  color_2d_tab_preview: {
    zh: "2D 预览",
    en: "2D Preview",
  },
  color_2d_tab_palette: {
    zh: "调色板",
    en: "Palette",
  },
  color_2d_tab_lut_grid: {
    zh: "LUT 颜色",
    en: "LUT Colors",
  },
  color_2d_no_preview: {
    zh: "暂无预览图，请先完成预览",
    en: "No preview available. Please generate a preview first.",
  },
  color_2d_generating_preview: {
    zh: "正在生成预览…",
    en: "Generating preview…",
  },
  preview_debug_main_2d: {
    zh: "2D 预览",
    en: "2D Preview",
  },
  color_2d_hold_view_original: {
    zh: "按住按钮或按住 Shift 键查看原图",
    en: "Hold this button or hold Shift to view the original image",
  },
  preview_debug_action_2d: {
    zh: "操作栏 2D 小预览",
    en: "ActionBar Mini Preview",
  },
  puzzle_enable: {
    zh: "启用拼图模式",
    en: "Enable Puzzle Mode",
  },
  puzzle_style: {
    zh: "拼图风格",
    en: "Puzzle Style",
  },
  puzzle_sizing_mode: {
    zh: "尺寸控制方式",
    en: "Sizing Mode",
  },
  puzzle_rows: {
    zh: "行数",
    en: "Rows",
  },
  puzzle_cols: {
    zh: "列数",
    en: "Columns",
  },
  puzzle_seed: {
    zh: "随机种子",
    en: "Seed",
  },
  puzzle_randomize_seed: {
    zh: "重新随机",
    en: "Randomize",
  },
  puzzle_large_format_disabled_hint: {
    zh: "拼图模式开启时，大画幅模式会被禁用。",
    en: "Large Format is disabled while puzzle mode is enabled.",
  },
  model_surface_large_format_disabled_hint: {
    zh: "模型贴图开启时，大画幅模式会被禁用。",
    en: "Large Format is disabled while model texture is enabled.",
  },
  large_format_model_surface_conflict: {
    zh: "大画幅模式不支持模型贴图：切片只会按平面图片和普通尺寸生成，不包含上传的模型。请关闭大画幅模式或模型贴图后再生成。",
    en: "Large Format does not support model texture: tiles would be cut from the flat image at the ordinary size, without the uploaded model. Turn off Large Format or model texture, then generate again.",
  },
  "tab.converter": {
    zh: "图像转换",
    en: "Converter",
  },
  "tab.lutManagement": {
    zh: "LUT管理",
    en: "LUT Management",
  },
  "tab.materialManagement": {
    zh: "耗材管理",
    en: "Material Management",
  },
  "tab.calibration": {
    zh: "生成校准板",
    en: "Calibration Board",
  },
  "tab.extractor": {
    zh: "LUT提取",
    en: "LUT Extractor",
  },
  "tab.gradientCardGenerate": {
    zh: "梯度卡生成",
    en: "Gradient Generator",
  },
  "tab.gradientCardExtract": {
    zh: "梯度卡提取",
    en: "Gradient Extractor",
  },
  "tab.materialLibrary": {
    zh: "耗材库",
    en: "Material Library",
  },
  "tab.materialCloudSync": {
    zh: "云端耗材库",
    en: "Cloud Material Library",
  },
  "tab.materialRecipe": {
    zh: "配方查询",
    en: "Recipe Query",
  },
  "tab.materialGamut": {
    zh: "色域覆盖",
    en: "Gamut Coverage",
  },
  "tab.materialCache": {
    zh: "求解缓存",
    en: "Solver Cache",
  },
  "tab.lutManager": {
    zh: "LUT 合并",
    en: "LUT Merge",
  },
  "tab.lutLibrary": {
    zh: "LUT库",
    en: "LUT Library",
  },
  "tab.lutCloudSync": {
    zh: "云端 LUT 库",
    en: "Cloud LUT Library",
  },
  "tab.lutDetails": {
    zh: "LUT 详情",
    en: "LUT Details",
  },
  "tab.lutCompare": {
    zh: "LUT 对比",
    en: "LUT Compare",
  },
  "tab.fiveColor": {
    zh: "配方查询",
    en: "Five-Color",
  },
  "tab.vectorizer": {
    zh: "图像转矢量",
    en: "Vectorizer",
  },
  "tab.workshop": {
    zh: "创意工坊",
    en: "Creative Workshop",
  },
  "tab.settings": {
    zh: "设置",
    en: "Settings",
  },
  "tab.colorEditor": {
    zh: "颜色编辑",
    en: "Color Editor",
  },
  "tab.converterCore": {
    zh: "核心设置",
    en: "Core Settings",
  },
  "tab.converterColor": {
    zh: "颜色调整",
    en: "Color Adjustment",
  },
  palette_mode_color_range: {
    zh: "相近颜色",
    en: "Similar colors",
  },
  selection_color_range_tolerance: {
    zh: "色差容差",
    en: "Tolerance",
  },
  selection_color_range_hint: {
    zh: "点击图中的颜色，会选中所有色差（ΔE00）不超过容差的色块；容差为 0 时只选完全相同的颜色。再点一次同一颜色可取消。",
    en: "Click a color on the image to select every block whose color difference (ΔE00) is within the tolerance; 0 selects only the exact color. Click the same color again to deselect.",
  },
  quick_replace_title: {
    zh: "快速换色与相似配方",
    en: "Quick recolor & similar recipes",
  },
  quick_replace_expand: {
    zh: "展开",
    en: "Expand",
  },
  quick_replace_collapse: {
    zh: "收起",
    en: "Collapse",
  },
  quick_replace_needs_selection: {
    zh: "先在左侧图像上选择区域（同颜色、相近颜色、点选色块或画笔），再在这里换色。",
    en: "Select an area on the image first (same color, similar colors, blocks or brush), then recolor it here.",
  },
  quick_replace_target_heading: {
    zh: "目标颜色 B",
    en: "Target color B",
  },
  quick_replace_eyedropper: {
    zh: "从图中取色",
    en: "Pick from image",
  },
  quick_replace_eyedropper_title: {
    zh: "点一下这个按钮，再点左侧图像上的任意一点，用那一点的颜色作为目标颜色 B（不会改变选区）",
    en: "Click this, then click any point on the image to use its color as target color B (the selection is not changed)",
  },
  quick_replace_eyedropper_active: {
    zh: "请在左侧图像上点击要取色的位置，按 Esc 取消。",
    en: "Click the point on the image whose color you want. Press Esc to cancel.",
  },
  quick_replace_target_hex_placeholder: {
    zh: "#ff8800",
    en: "#ff8800",
  },
  quick_replace_target_hex_invalid: {
    zh: "请输入 6 位十六进制颜色，例如 #ff8800",
    en: "Enter a 6-digit hex color, e.g. #ff8800",
  },
  quick_replace_target_from_image: {
    zh: "从图中已有颜色选取",
    en: "Pick from colors already in the image",
  },
  quick_replace_nearest_printable: {
    zh: "最接近 B 的可打印颜色",
    en: "Nearest printable color to B",
  },
  quick_replace_replace_button: {
    zh: "把选区替换成这个颜色",
    en: "Replace selection with this color",
  },
  quick_replace_recipes_heading: {
    zh: "相似配方",
    en: "Similar recipes",
  },
  quick_replace_reference: {
    zh: "参考色",
    en: "Reference",
  },
  quick_replace_basis_selection: {
    zh: "按选区颜色",
    en: "From selection",
  },
  quick_replace_basis_target: {
    zh: "按目标颜色 B",
    en: "From color B",
  },
  quick_replace_reference_colors: {
    zh: "选区包含多种颜色，点击选择参考色",
    en: "The selection has several colors; click one to use as reference",
  },
  quick_replace_recipes_loading: {
    zh: "正在查找相似配方…",
    en: "Finding similar recipes…",
  },
  quick_replace_recipes_empty: {
    zh: "没有找到可用的配方",
    en: "No printable recipes found",
  },
  quick_replace_recipes_pick_reference: {
    zh: "选择区域或输入目标颜色 B 后，这里会列出颜色最接近的配方。",
    en: "Select an area or enter target color B to list the closest recipes here.",
  },
  quick_replace_recipes_error: {
    zh: "配方推荐加载失败，请重新生成预览后再试。",
    en: "Could not load recipe suggestions. Regenerate the preview and try again.",
  },
  quick_replace_recipe_apply: {
    zh: "替换",
    en: "Apply",
  },
  quick_replace_recipe_apply_title: {
    zh: "把选区替换为 {hex}（{layers}）",
    en: "Replace the selection with {hex} ({layers})",
  },
  quick_replace_recipe_layers_hint: {
    zh: "色块从左到右：观察面 → 底部",
    en: "Chips left to right: viewing face → bottom",
  },
  quick_replace_source_lut: {
    zh: "实测",
    en: "Measured",
  },
  quick_replace_source_lut_title: {
    zh: "来自 LUT 实测色卡，打印结果最可靠",
    en: "From the measured LUT; the most reliable print result",
  },
  quick_replace_source_predictive: {
    zh: "预测",
    en: "Predicted",
  },
  quick_replace_source_predictive_title: {
    zh: "由预测模型估算的颜色，实际打印可能略有差异；应用后需要重新选择区域",
    en: "Estimated by the prediction model; the print may differ slightly. Re-select the area after applying",
  },
  quick_replace_in_image: {
    zh: "图中已有",
    en: "In image",
  },
  quick_replace_in_image_title: {
    zh: "当前图像里已经用到了这个颜色",
    en: "This color is already used in the current image",
  },
  quick_replace_delta_e_value: {
    zh: "色差 ΔE {value}",
    en: "ΔE {value}",
  },
  quick_replace_delta_e_close: {
    zh: "几乎一致",
    en: "Near match",
  },
  quick_replace_delta_e_near: {
    zh: "接近",
    en: "Close",
  },
  quick_replace_delta_e_far: {
    zh: "差异明显",
    en: "Visible difference",
  },
  "tab.converterAdvanced": {
    zh: "创意中心",
    en: "Creative Center",
  },
  "settings.title": {
    zh: "系统设置",
    en: "System Settings",
  },
  "settings.desc": {
    zh: "设置会自动保存在当前设备。",
    en: "Settings are saved automatically on this device.",
  },
  "settings.build_plate": {
    zh: "打印板",
    en: "Build Plate",
  },
  "settings.build_plate_hint": {
    zh: "选择会写入 3MF，并按切片软件与打印机型号分别记忆。",
    en: "The choice is written to 3MF and remembered for each slicer and printer model.",
  },
  "settings.machine_dialog_title": {
    zh: "选择打印设备",
    en: "Choose Print Device",
  },
  "settings.machine_dialog_description": {
    zh: "先选择切片软件，再搜索并选择兼容的打印机与喷嘴。",
    en: "Choose a slicer, then search for a compatible printer and nozzle.",
  },
  "settings.machine_dialog_close": {
    zh: "关闭",
    en: "Close",
  },
  "settings.machine_dialog_done": {
    zh: "完成",
    en: "Done",
  },
  "settings.machine_search_label": {
    zh: "搜索打印机",
    en: "Search printers",
  },
  "settings.machine_search_placeholder": {
    zh: "输入品牌或型号",
    en: "Search by brand or model",
  },
  "settings.machine_search_empty": {
    zh: "没有找到兼容的打印机",
    en: "No compatible printers found",
  },
  "settings.machine_search_empty_hint": {
    zh: "请尝试其他关键词，或切换上方的切片软件。",
    en: "Try another search or change the slicer above.",
  },
  "settings.machine_options_loading": {
    zh: "正在加载设备…",
    en: "Loading devices…",
  },
  "settings.maintenance": {
    zh: "维护",
    en: "Maintenance",
  },
  "settings.fancy_loading": {
    zh: "粒子特效加载动画",
    en: "Particle Effect Loading",
  },
  "settings.fancy_loading_desc": {
    zh: "启用七彩粒子聚合加载特效，关闭后使用轻量级扫描线动画",
    en: "Enable rainbow particle convergence effect, disable for lightweight scan line animation",
  },
  "settings.clear_cache_desc": {
    zh: "清除后端临时文件和缓存数据",
    en: "Clear backend temporary files and cached data",
  },
  "settings.advanced": {
    zh: "高级",
    en: "Advanced",
  },
  "settings.completion_notifications_enable_label": {
    zh: "完成通知",
    en: "Completion notifications",
  },
  "settings.solver_cache_density_enable_label": {
    zh: "颜色计算精度",
    en: "Color calculation quality",
  },
  "settings.solver_cache_density_option_64": {
    zh: "低（64³）",
    en: "Low (64³)",
  },
  "settings.solver_cache_density_option_128": {
    zh: "中（128³）",
    en: "Medium (128³)",
  },
  "settings.solver_cache_density_option_256": {
    zh: "高（256³）",
    en: "High (256³)",
  },
  "settings.solver_cache_density_option_512": {
    zh: "极高（512³）",
    en: "Very high (512³)",
  },
  "settings.solver_cache_density_option_1024": {
    zh: "极致（1024³）",
    en: "Ultra (1024³)",
  },
  "settings.solver_cache_density_option_2048": {
    zh: "极致+（2048³，覆盖全部可达配方）",
    en: "Ultra+ (2048³, captures every reachable recipe)",
  },
  "settings.svg_pixels_per_mm_description": {
    zh: "仅控制高保真模式下 SVG 转为像素图时的清晰度；矢量模式不受影响。",
    en: "Controls SVG rasterization clarity only in High-Fidelity mode; Vector mode is unaffected.",
  },
  "settings.svg_pixels_per_mm_scope": {
    zh: "仅适用于高保真模式下的 SVG；矢量模式不受影响。",
    en: "Only applies to SVG in High-Fidelity mode; Vector mode is unaffected.",
  },
  "settings.auto_replace_gradient_heading": {
    zh: "自动合并渐变色",
    en: "Merge gradient colors automatically",
  },
  "settings.auto_replace_gradient_description": {
    zh: "预览时将渐变中的近似耗材色合并为单色，会减少渐变细节。已有的合并可在颜色工作站撤销。",
    en: "Merge similar material colors into a single color during preview, reducing gradient detail. Applied merges can be undone in the Color Workstation.",
  },
  "settings.auto_replace_gradient_label": {
    zh: "自动合并渐变色",
    en: "Merge gradient colors automatically",
  },
  "settings.auto_replace_gradient_default_hint": {
    zh: "默认关闭：预览保留原始渐变，由你在颜色工作站里按需替换。",
    en: "Off by default: previews keep the original banded gradient, you apply the fix manually from the Color Workstation.",
  },
  action_preview_with_gradient: {
    zh: "预览并合并渐变色…",
    en: "Previewing and merging gradients…",
  },
  action_auto_gradient_hint: {
    zh: "将渐变合并为单色。已有合并可在颜色工作站撤销。",
    en: "Gradients become single colors. Undo applied merges in the Color Workstation.",
  },
  "settings.slicer_settings": {
    zh: "切片软件设置",
    en: "Slicer Settings",
  },
  "settings.slicer_software": {
    zh: "切片软件",
    en: "Slicer Software",
  },
  "settings.printer_model": {
    zh: "打印机型号",
    en: "Printer Model",
  },
  "settings.bed_size": {
    zh: "打印床尺寸",
    en: "Bed Size",
  },
  "settings.nozzle_size": {
    zh: "喷嘴尺寸",
    en: "Nozzle Size",
  },
  "settings.device_profile": {
    zh: "设备配置",
    en: "Device Profile",
  },
  "settings.template_compatibility_note": {
    zh: "模板须匹配当前打印机、喷嘴和切片软件，不匹配时会报错。",
    en: "The template must match the current printer, nozzle, and slicer; mismatches produce an error.",
  },
  "settings.custom_slicer_path": {
    zh: "手动切片软件路径",
    en: "Manual slicer app path",
  },
  "settings.nozzle_count": {
    zh: "喷头数量",
    en: "Nozzle Count",
  },
  "settings.dual_head": {
    zh: "双头",
    en: "Dual Head",
  },
  "settings.single_head": {
    zh: "单头",
    en: "Single Head",
  },
  "loading.generating": {
    zh: "模型生成中...",
    en: "Generating model...",
  },
  app_header_title: {
    zh: "Lumina Studio 2",
    en: "Lumina Studio 2",
  },
  app_checking_backend: {
    zh: "正在检查后端…",
    en: "Checking backend…",
  },
  app_backend_connected: {
    zh: "后端已连接",
    en: "Backend Connected",
  },
  app_backend_unreachable: {
    zh: "后端不可达",
    en: "Backend Unreachable",
  },
  app_reset_layout: {
    zh: "重置布局",
    en: "Reset Layout",
  },
  app_3d_scene_error: {
    zh: "3D 场景加载失败",
    en: "3D scene failed to load",
  },
  viewer_scene_recovery_hint: {
    zh: "可以重试加载 3D 预览，图片和参数会保留。若仍失败，请检查浏览器的图形加速设置。",
    en: "Retry the 3D preview; your image and settings are kept. If it still fails, check your browser's graphics acceleration settings.",
  },
  viewer_retry_scene: {
    zh: "重试 3D 预览",
    en: "Retry 3D preview",
  },
  viewer_vector_fallback_complexity: {
    zh: "这张 SVG 超出了平滑预览的复杂度上限，当前显示像素分区预览。",
    en: "This SVG exceeds the smooth preview limit. Showing a pixel-based preview.",
  },
  viewer_vector_fallback_geometry: {
    zh: "这张图的轮廓暂时无法生成平滑预览，当前显示像素分区预览。",
    en: "A smooth preview is unavailable for these outlines. Showing a pixel-based preview.",
  },
  viewer_lighting_fallback: {
    zh: "环境光照加载失败，已使用基础光照。",
    en: "Environment lighting could not load. Using basic lighting.",
  },
  viewer_retry_lighting: {
    zh: "重试光照",
    en: "Retry lighting",
  },
  app_toggle_language: {
    zh: "切换语言",
    en: "Toggle language",
  },
  app_toggle_theme: {
    zh: "切换主题",
    en: "Toggle theme",
  },
  app_quit_confirm_title: {
    zh: "退出确认",
    en: "Quit Confirmation",
  },
  app_quit_confirm_message: {
    zh: "确定要退出 Lumina Studio 吗？",
    en: "Are you sure you want to quit Lumina Studio?",
  },
  app_quit_quit: {
    zh: "退出",
    en: "Quit",
  },
  app_quit_cancel: {
    zh: "取消",
    en: "Cancel",
  },
  lut_manager_title: {
    zh: "LUT 合并工具",
    en: "LUT Merge Tool",
  },
  lut_manager_desc: {
    zh: "将多个 LUT 合并为一个，支持 Delta-E 去重。主 LUT 必须为 6-Color 或 8-Color 模式。",
    en: "Merge multiple LUTs into one with Delta-E dedup. Primary LUT must be 6-Color or 8-Color mode.",
  },
  lut_details_title: {
    zh: "LUT 详情浏览",
    en: "LUT Details Browser",
  },
  lut_details_desc: {
    zh: "查找 LUT，并查看其颜色、材料和分布图。",
    en: "Find LUTs and inspect their colors, materials, and distribution charts.",
  },
  lut_error_missing_refresh: {
    zh: "该 LUT 已不存在，请刷新列表后重试。",
    en: "The selected LUT no longer exists. Refresh the list and try again.",
  },
  lut_compare_title: {
    zh: "LUT 对比工具",
    en: "LUT Compare Tool",
  },
  cal_generate_btn_panel: {
    zh: "生成校准板",
    en: "Generate Calibration",
  },
  calibration_generation_failed: {
    zh: "校准板生成失败，请稍后重试。",
    en: "Calibration generation failed. Please try again.",
  },
  ext_cc_clear_corners_btn: {
    zh: "清除色卡角点",
    en: "Clear Card Corners",
  },
  ext_cc_step2_title: {
    zh: "第 2 步：标记校准板",
    en: "Step 2: Mark Calibration Board",
  },
  ext_cc_step2_hint: {
    zh: "校色完成，请在校正后的图片上点击校准板的 4 个角点，然后提取",
    en: "Calibration done. Click the 4 corners of the calibration board on the corrected image, then extract.",
  },
  ext_cc_close_btn: {
    zh: "关闭",
    en: "Close",
  },
  ext_cc_confirm_preview_failed: {
    zh: "校色预览加载失败，请重试或重新执行校色。",
    en: "Failed to load the calibrated preview. Try again or recalibrate.",
  },
  ext_canvas_upload_hint_en: {
    zh: "上传校准板照片以开始",
    en: "Upload a calibration board photo to begin",
  },
  basic_crop_image: {
    zh: "裁切与旋转",
    en: "Crop & Rotate",
  },
  basic_crop_after_upload: {
    zh: "上传后裁剪",
    en: "Crop After Upload",
  },
  basic_crop_after_upload_hint: {
    zh: "勾选后，每次上传图片会先弹出裁剪窗口，方便只保留想打印的部分。",
    en: "When checked, a crop dialog opens after each upload so you can keep only the part you want to print.",
  },
  basic_image_rotation_label: {
    zh: "图像旋转",
    en: "Image Rotation",
  },
  basic_image_rotation_apply: {
    zh: "应用旋转",
    en: "Apply Rotation",
  },
  basic_image_rotation_hint: {
    zh: "旋转会直接更新当前图片；后续预览和导出都会使用旋转后的图像。",
    en: "Rotation updates the current image; later previews and exports use the rotated image.",
  },
  basic_image_rotation_failed: {
    zh: "图像旋转失败",
    en: "Failed to rotate image",
  },
  basic_lut_manufacturer_label: {
    zh: "选择LUT",
    en: "Select LUT",
  },
  basic_lut_manufacturer_placeholder: {
    zh: "选择 LUT 数据库…",
    en: "Choose a LUT database…",
  },
  basic_lut_unlabeled_brand: {
    zh: "个人",
    en: "Personal",
  },
  basic_lut_placeholder: {
    zh: "选择 LUT...",
    en: "Select LUT...",
  },
  basic_lut_lut_placeholder: {
    zh: "选择 LUT",
    en: "Select a LUT",
  },
  basic_lut_no_brand_hint: {
    zh: "请先选择 LUT 品牌",
    en: "Pick a LUT brand first",
  },
  basic_lut_selected_count: {
    zh: "已选",
    en: "Selected",
  },
  basic_lut_color_mode_bw: {
    zh: "黑白",
    en: "BW",
  },
  basic_lut_color_mode_4color: {
    zh: "4 色",
    en: "4-Color",
  },
  basic_lut_color_mode_4color_cmyw: {
    zh: "4 色 CMYW",
    en: "4-Color (CMYW)",
  },
  basic_lut_color_mode_4color_rybw: {
    zh: "4 色 RYBW",
    en: "4-Color (RYBW)",
  },
  basic_lut_color_mode_5color_ext: {
    zh: "5 色扩展",
    en: "5-Color Extended",
  },
  basic_lut_color_mode_5color_ext_1444: {
    zh: "5 色扩展 1444",
    en: "5-Color Extended (1444)",
  },
  basic_lut_color_mode_6color: {
    zh: "6 色",
    en: "6-Color",
  },
  basic_lut_color_mode_6color_cmywgk: {
    zh: "6 色 CMYWGK",
    en: "6-Color (CMYWGK 1296)",
  },
  basic_lut_color_mode_6color_rybwgk: {
    zh: "6 色 RYBWGK",
    en: "6-Color (RYBWGK 1296)",
  },
  basic_lut_color_mode_8color: {
    zh: "8 色",
    en: "8-Color",
  },
  basic_lut_color_mode_8color_max: {
    zh: "8 色 Max",
    en: "8-Color Max",
  },
  basic_lut_color_mode_merged: {
    zh: "合并 LUT",
    en: "Merged",
  },
  basic_lut_upload: {
    zh: "上传",
    en: "Upload",
  },
  basic_lut_refresh: {
    zh: "刷新",
    en: "Refresh",
  },
  basic_lut_refresh_tooltip: {
    zh: "重新读取 LUT 目录",
    en: "Reload LUT directory",
  },
  basic_lut_upload_success: {
    zh: "LUT 上传成功",
    en: "LUT uploaded",
  },
  basic_lut_upload_error: {
    zh: "LUT 上传失败",
    en: "LUT upload failed",
  },
  basic_color_mode_label: {
    zh: "色彩模式",
    en: "Color Mode",
  },
  basic_source_version_label: {
    zh: "色彩数据来源",
    en: "Color Data Source",
  },
  basic_source_version_hint: {
    zh: "选择配色数据从哪里来：\n• 耗材档案（推荐）：按单种耗材建档，自由搭配。可以下载现成档案，也可以打印黑白梯度卡自行校准。\n• 经典 LUT：使用一组耗材的实测配方色表，适合继续使用已有 LUT。\n两种方式都需要匹配实际耗材与校准条件。",
    en: "Choose where the color data comes from:\n• Material profiles (recommended): profile individual filaments and combine them freely. Download existing profiles or calibrate with black and white gradient cards.\n• Classic LUT: measured recipe colors for a set of filaments, suitable for continuing with an existing LUT.\nBoth require matching filaments and calibration conditions.",
  },
  basic_source_version_legacy: {
    zh: "经典 LUT",
    en: "Classic LUT",
  },
  basic_source_version_native: {
    zh: "\u53cd\u63a8LUT",
    en: "Inferred LUT",
  },
  basic_source_version_material: {
    zh: "\u8017\u6750\u6863\u6848",
    en: "Material Archive",
  },
  basic_material_select_label: {
    zh: "\u9009\u62e9\u8017\u6750",
    en: "Select Materials",
  },
  basic_material_loading: {
    zh: "\u52a0\u8f7d\u8017\u6750\u5e93\u2026",
    en: "Loading materials\u2026",
  },
  basic_material_empty: {
    zh: "还没有耗材档案，先查找现成档案，或用梯度卡自行建档。",
    en: "No material profiles yet. Find existing profiles or create your own with gradient cards.",
  },
  basic_material_selected_count: {
    zh: "\u5df2\u9009\u8017\u6750",
    en: "Selected",
  },
  basic_material_layer_count_label: {
    zh: "\u53e0\u8272\u5c42\u6570",
    en: "Color Layers",
  },
  basic_material_layer_count_hint: {
    zh: "每个颜色由几层耗材叠成。层数越多，能叠出的颜色和过渡越丰富，但打印时间越长。",
    en: "How many material layers are stacked to form each color. More layers give richer colors and smoother transitions but take longer to print.",
  },
  basic_material_dynamic_layer_count_label: {
    zh: "动态调整有效叠层数",
    en: "Dynamic effective layer count",
  },
  basic_material_dynamic_layer_count_hint: {
    zh: "为每种目标颜色在设定范围内选择综合色差最小的有效层数；色差相近时优先使用更短配方。",
    en: "Choose the best effective layer count for each target color within the configured range, preferring shorter recipes when color differences are close.",
  },
  basic_material_min_layer_count_label: {
    zh: "最小有效叠层数",
    en: "Minimum effective layers",
  },
  basic_material_min_layer_count_hint: {
    zh: "每种颜色配方允许使用的最少有效颜色层数。",
    en: "Minimum number of effective color layers allowed for each recipe.",
  },
  basic_material_max_layer_count_label: {
    zh: "最大有效叠层数",
    en: "Maximum effective layers",
  },
  basic_material_max_layer_count_hint: {
    zh: "每种颜色配方允许使用的最多有效颜色层数，也是最终模型的统一打印层数。",
    en: "Maximum number of effective color layers allowed per recipe and the uniform printed layer count of the final model.",
  },
  basic_material_layer_height_label: {
    zh: "\u5c42\u9ad8",
    en: "Layer Height",
  },
  basic_material_layer_height_hint: {
    zh: "\u6253\u5370\u65f6\u6bcf\u4e00\u5c42\u7684\u539a\u5ea6\uff08\u6beb\u7c73\uff09\u3002\u8fd9\u91cc\u9009\u7684\u6570\u503c\u8981\u548c\u5207\u7247\u8f6f\u4ef6\u91cc\u7684\u5c42\u9ad8\u4e00\u81f4\uff0c\u5426\u5219\u53e0\u51fa\u6765\u7684\u989c\u8272\u4f1a\u4e0d\u51c6\u3002",
    en: "Thickness of each printed layer (mm). Must match the layer height in your slicer, or the blended colors will be off.",
  },
  basic_material_backing_label: {
    zh: "\u5e95\u677f\u8017\u6750",
    en: "Base Plate Material",
  },
  basic_material_backing_hint: {
    zh: "\u57ab\u5728\u753b\u9762\u6700\u5e95\u4e0b\u7684\u8017\u6750\uff0c\u76f8\u5f53\u4e8e\u6574\u5e45\u56fe\u7684\u80cc\u666f\u8272\u3002\u901a\u5e38\u9009\u767d\u8272\uff0c\u989c\u8272\u8fd8\u539f\u6548\u679c\u6700\u597d\u3002",
    en: "The material placed under the whole image, acting as its background color. White usually gives the most accurate colors.",
  },
  basic_material_backing_placeholder: {
    zh: "\u5148\u9009\u62e9\u8017\u6750",
    en: "Select materials first",
  },
  basic_material_picker_open: {
    zh: "\u9009\u62e9\u8017\u6750\u2026",
    en: "Choose materials\u2026",
  },
  basic_material_picker_dialog_title: {
    zh: "\u9009\u62e9\u8017\u6750",
    en: "Choose Materials",
  },
  basic_material_picker_dialog_subtitle: {
    zh: "\u52fe\u9009\u8981\u53c2\u4e0e\u8c03\u8272\u7684\u8017\u6750\uff08\u53ef\u591a\u9009\uff09",
    en: "Pick materials to use for color blending (multi-select)",
  },
  basic_material_picker_done: {
    zh: "\u5b8c\u6210",
    en: "Done",
  },
  basic_material_picker_clear: {
    zh: "\u6e05\u7a7a",
    en: "Clear all",
  },
  basic_material_picker_select_all: {
    zh: "\u5168\u9009",
    en: "Select all",
  },
  basic_material_picker_deselect_all: {
    zh: "\u6e05\u7a7a\u9009\u62e9",
    en: "Deselect all",
  },
  basic_material_picker_remove_selected: {
    zh: "移除 {material}",
    en: "Remove {material}",
  },
  basic_material_picker_selected_label: {
    zh: "已选",
    en: "Selected",
  },
  material_selection_presets_title: {
    zh: "耗材组合预设",
    en: "Material selection presets",
  },
  material_selection_presets_hint: {
    zh: "将已选耗材档案按顺序保存在本机。预设不包含打印机或切片软件参数。",
    en: "Save ordered selections of material profiles on this device. Printer and slicer settings are not included.",
  },
  material_selection_presets_name: {
    zh: "预设名称",
    en: "Preset name",
  },
  material_selection_presets_save: {
    zh: "保存当前组合",
    en: "Save current selection",
  },
  material_selection_presets_pick_first: {
    zh: "请先选好可用的耗材档案，再保存组合。",
    en: "Select available material profiles before saving a preset.",
  },
  material_selection_presets_duplicate: {
    zh: "已有同名预设，请换个名称。",
    en: "A preset with that name already exists. Use a different name.",
  },
  material_selection_presets_storage_error: {
    zh: "无法写入本机存储；预设没有更改。",
    en: "Could not write to local storage. Presets were not changed.",
  },
  material_selection_presets_saved: {
    zh: "耗材组合已保存。",
    en: "Material selection saved.",
  },
  material_selection_presets_empty: {
    zh: "暂无保存的耗材组合。",
    en: "No saved material selections yet.",
  },
  material_selection_presets_count: {
    zh: "{count} 个耗材档案",
    en: "{count} material profiles",
  },
  material_selection_presets_missing: {
    zh: "有 {count} 个档案不可用。请恢复原档案后再应用。",
    en: "{count} profiles are unavailable. Restore the original profiles before applying.",
  },
  material_selection_presets_delete_hint: {
    zh: "删除此预设不会删除耗材档案。",
    en: "Deleting this preset does not remove its material profiles.",
  },
  material_selection_presets_keep: {
    zh: "保留预设",
    en: "Keep preset",
  },
  material_selection_presets_confirm_delete: {
    zh: "确认删除预设",
    en: "Confirm delete preset",
  },
  material_selection_presets_apply: {
    zh: "应用预设",
    en: "Apply preset",
  },
  material_selection_presets_delete: {
    zh: "删除预设",
    en: "Delete preset",
  },
  material_selection_presets_back: {
    zh: "返回耗材列表",
    en: "Back to material list",
  },
  basic_material_picker_close: {
    zh: "\u5173\u95ed",
    en: "Close",
  },
  basic_material_picker_search_placeholder: {
    zh: "搜索耗材、品牌或作者…",
    en: "Search materials, brands, or authors…",
  },
  basic_material_picker_search_clear: {
    zh: "\u6e05\u9664\u641c\u7d22",
    en: "Clear search",
  },
  basic_material_picker_no_match: {
    zh: "\u6ca1\u6709\u5339\u914d\u7684\u8017\u6750",
    en: "No materials match your search",
  },
  basic_material_picker_tab_favorites: {
    zh: "收藏",
    en: "Favorites",
  },
  basic_material_picker_tab_all: {
    zh: "全部",
    en: "All",
  },
  basic_material_picker_tab_pla: {
    zh: "PLA",
    en: "PLA",
  },
  basic_material_picker_tab_petg: {
    zh: "PETG",
    en: "PETG",
  },
  basic_material_picker_tab_other: {
    zh: "其他",
    en: "Other",
  },
  basic_material_picker_all_brands: {
    zh: "全部品牌",
    en: "All brands",
  },
  basic_material_picker_brand_filter_label: {
    zh: "品牌",
    en: "Brand",
  },
  basic_material_picker_sort_label: {
    zh: "排序",
    en: "Sort",
  },
  basic_material_picker_sort_name: {
    zh: "按名称",
    en: "Name",
  },
  basic_material_picker_sort_recent: {
    zh: "最近使用",
    en: "Recently used",
  },
  basic_material_picker_unknown_type: {
    zh: "未分类",
    en: "Unclassified",
  },
  basic_material_picker_unknown_author: {
    zh: "未知作者",
    en: "Unknown contributor",
  },
  basic_material_picker_profile_count: {
    zh: "{count} 份档案",
    en: "{count} profiles",
  },
  basic_material_picker_verification_count: {
    zh: "验证 {count} 次",
    en: "{count} verifications",
  },
  basic_material_picker_delta_e: {
    zh: "ΔE {value}",
    en: "ΔE {value}",
  },
  basic_material_picker_expand_profiles: {
    zh: "展开 {material} 的档案",
    en: "Expand profiles for {material}",
  },
  basic_material_picker_collapse_profiles: {
    zh: "收起 {material} 的档案",
    en: "Collapse profiles for {material}",
  },
  basic_material_picker_select_material: {
    zh: "选择 {material}",
    en: "Select {material}",
  },
  basic_material_picker_deselect_material: {
    zh: "取消选择 {material}",
    en: "Deselect {material}",
  },
  basic_material_picker_select_profile: {
    zh: "选择 {material}（{author}）档案",
    en: "Select the {material} profile by {author}",
  },
  basic_material_picker_favorite_profile: {
    zh: "收藏 {material}（{author}）",
    en: "Favorite {material} by {author}",
  },
  basic_material_picker_unfavorite_profile: {
    zh: "取消收藏 {material}（{author}）",
    en: "Remove {material} by {author} from favorites",
  },
  basic_material_picker_empty_favorites: {
    zh: "还没有收藏耗材档案",
    en: "No material profiles have been favorited yet",
  },
  basic_material_picker_mixed_status: {
    zh: "当前选择包含 {types}。",
    en: "The current selection contains {types}.",
  },
  basic_material_picker_type_count: {
    zh: "{type} {count} 项",
    en: "{type} {count}",
  },
  basic_material_picker_mixed_confirm_title: {
    zh: "确认混合耗材类型？",
    en: "Confirm mixed material types?",
  },
  basic_material_picker_mixed_confirm_body: {
    zh: "当前选择包含 {types}。请确认喷嘴温度、热床温度和层间粘结符合你的打印方案。",
    en: "The current selection contains {types}. Confirm that nozzle temperature, bed temperature, and inter-layer adhesion fit your print plan.",
  },
  basic_material_picker_mixed_back: {
    zh: "返回调整",
    en: "Go back",
  },
  basic_material_picker_mixed_continue: {
    zh: "仍然使用",
    en: "Use anyway",
  },
  basic_material_picker_load_error: {
    zh: "耗材列表加载失败，请重试。",
    en: "The material library could not be loaded. Try again.",
  },
  basic_material_picker_retry: {
    zh: "重试",
    en: "Retry",
  },
  basic_material_cache_section_title: {
    zh: "穷举缓存",
    en: "Exhaustive Cache",
  },
  basic_material_cache_section_description: {
    zh: "为当前耗材组合构建 Lab 网格配方库，后续出图直接查表。",
    en: "Build a Lab-grid recipe library for this palette so future conversions are served from cache.",
  },
  basic_material_cache_active_grid_label: {
    zh: "当前穷举数量：{tier}（{grid}³）。可在设置里切换。",
    en: "Current density: {tier} ({grid}³). Change in Settings.",
  },
  basic_material_cache_status_idle: {
    zh: "请选择至少一种耗材后查看缓存状态。",
    en: "Select at least one material to view cache status.",
  },
  basic_material_cache_status_checking: {
    zh: "正在检查缓存\u2026",
    en: "Checking cache\u2026",
  },
  basic_material_cache_status_ready: {
    zh: "缓存已就绪",
    en: "Cache ready",
  },
  basic_material_cache_status_missing: {
    zh: "缓存未构建",
    en: "Cache not built",
  },
  basic_material_cache_status_error: {
    zh: "缓存状态查询失败",
    en: "Failed to query cache status",
  },
  basic_material_cache_status_error_detail: {
    zh: "缓存状态查询失败，请稍后重试。",
    en: "Failed to query the cache status. Please try again later.",
  },
  basic_material_cache_fallback_hint: {
    zh: "未构建缓存时，参数调整不会自动预览；仍可手动预览，但会使用临时候选求解器，耗时较长，结果可能与持久缓存不同。",
    en: "When no cache is available, parameter changes will not auto-preview. You can still preview manually with the temporary candidate solver; it may take longer and differ from a persisted-cache result.",
  },
  basic_material_cache_combination_limit_hint: {
    zh: "组合数超出穷举缓存预算。请使用下方的智能缓存（候选运行时），无需减少耗材或层数。",
    en: "This combination exceeds the exhaustive cache budget. Use the smart cache (candidate runtime) below, keeping all your materials and layers.",
  },
  basic_material_cache_layer_limit_hint: {
    zh: "穷举缓存最多支持 {max} 层。更多层数请使用下方的智能缓存。",
    en: "Exhaustive caches support up to {max} layers. For deeper stacks, use the smart cache below.",
  },
  basic_material_cache_build_button: {
    zh: "立即构建缓存",
    en: "Build cache now",
  },
  basic_material_cache_building_label: {
    zh: "正在构建\u2026",
    en: "Building\u2026",
  },
  basic_material_cache_building_hint: {
    zh: "穷举 {combinations} 种组合并落盘，大约需要 {seconds} 秒。",
    en: "Enumerating {combinations} combinations and writing to disk — about {seconds} seconds.",
  },
  basic_material_cache_rebuild_button: {
    zh: "重新构建",
    en: "Rebuild",
  },
  basic_material_cache_delete_button: {
    zh: "删除缓存",
    en: "Delete cache",
  },
  basic_material_cache_charts_show_button: {
    zh: "查看色彩分布图",
    en: "View color charts",
  },
  basic_material_cache_charts_hide_button: {
    zh: "收起色彩分布图",
    en: "Hide color charts",
  },
  basic_material_cache_charts_loading: {
    zh: "正在加载色彩分布图…",
    en: "Loading color charts…",
  },
  basic_material_cache_charts_error: {
    zh: "色彩分布图加载失败：{message}",
    en: "Failed to load color charts: {message}",
  },
  basic_material_cache_charts_failed: {
    zh: "色彩分布图加载失败，请稍后重试。",
    en: "Failed to load the color charts. Please try again later.",
  },
  basic_material_cache_confirm_delete: {
    zh: "确认删除当前组合的缓存？",
    en: "Delete the cache for this combination?",
  },
  basic_material_cache_built_at_label: {
    zh: "构建时间",
    en: "Built at",
  },
  basic_material_cache_size_label: {
    zh: "缓存大小",
    en: "Cache size",
  },
  basic_material_cache_coverage_label: {
    zh: "覆盖格数",
    en: "Cell coverage",
  },
  basic_material_cache_mean_delta_e_label: {
    zh: "平均 ΔE",
    en: "Mean ΔE",
  },
  basic_material_cache_max_delta_e_label: {
    zh: "最大 ΔE",
    en: "Max ΔE",
  },
  basic_material_cache_build_time_label: {
    zh: "构建耗时",
    en: "Build time",
  },
  basic_material_cache_units_seconds: {
    zh: "{seconds} 秒",
    en: "{seconds} s",
  },
  basic_material_cache_units_mb: {
    zh: "{mb} MB",
    en: "{mb} MB",
  },
  basic_material_cache_build_error: {
    zh: "构建失败：{message}",
    en: "Build failed: {message}",
  },
  basic_material_cache_build_failed: {
    zh: "缓存构建失败，请稍后重试。",
    en: "Cache build failed. Please try again later.",
  },
  basic_material_cache_delete_error: {
    zh: "删除失败：{message}",
    en: "Delete failed: {message}",
  },
  basic_material_cache_delete_failed: {
    zh: "缓存删除失败，请稍后重试。",
    en: "Cache delete failed. Please try again later.",
  },
  basic_material_runtime_section_title: {
    zh: "智能配方缓存",
    en: "Smart Recipe Cache",
  },
  basic_material_runtime_section_description: {
    zh: "为大耗材组合预生成覆盖广的配方，加速颜色匹配。",
    en: "Precompute broad recipe coverage for large material palettes to speed color matching.",
  },
  basic_material_runtime_status_idle: {
    zh: "请选择至少一种耗材后查看智能缓存状态。",
    en: "Select at least one material to view smart cache status.",
  },
  basic_material_runtime_status_checking: {
    zh: "正在检查智能缓存…",
    en: "Checking smart cache…",
  },
  basic_material_runtime_status_ready: {
    zh: "智能缓存已就绪",
    en: "Smart cache ready",
  },
  basic_material_runtime_status_missing: {
    zh: "配方缓存未构建",
    en: "Smart recipe cache not built",
  },
  basic_material_runtime_status_error: {
    zh: "智能缓存状态查询失败",
    en: "Failed to query smart cache status",
  },
  basic_material_runtime_status_error_detail: {
    zh: "智能缓存状态查询失败，请稍后重试。",
    en: "Failed to query the smart cache status. Please try again later.",
  },
  basic_material_runtime_budget_label: {
    zh: "缓存规模",
    en: "Cache size",
  },
  basic_material_runtime_budget_option_1048576: {
    zh: "快速 1M",
    en: "Fast 1M",
  },
  basic_material_runtime_budget_option_4194304: {
    zh: "标准 4M",
    en: "Standard 4M",
  },
  basic_material_runtime_budget_option_8388608: {
    zh: "高精度 8M",
    en: "High 8M",
  },
  basic_material_runtime_budget_option_33554432: {
    zh: "推荐 32M",
    en: "Recommended 32M",
  },
  basic_material_runtime_budget_option_67108864: {
    zh: "极高 64M",
    en: "Extreme 64M",
  },
  basic_material_runtime_missing_hint: {
    zh: "未构建时，系统会按需临时生成一份小规模配方缓存。",
    en: "When no smart cache is saved, the system builds a small recipe cache on demand.",
  },
  basic_material_runtime_build_button: {
    zh: "构建智能缓存",
    en: "Build smart cache",
  },
  basic_material_runtime_rebuild_button: {
    zh: "重建智能缓存",
    en: "Rebuild smart cache",
  },
  basic_material_runtime_delete_button: {
    zh: "删除智能缓存",
    en: "Delete smart cache",
  },
  basic_material_runtime_charts_show_button: {
    zh: "查看配方覆盖图",
    en: "View recipe coverage",
  },
  basic_material_runtime_charts_hide_button: {
    zh: "收起配方覆盖图",
    en: "Hide recipe coverage",
  },
  basic_material_runtime_charts_loading: {
    zh: "正在加载配方覆盖图…",
    en: "Loading recipe coverage…",
  },
  basic_material_runtime_charts_error: {
    zh: "配方覆盖图加载失败：{message}",
    en: "Failed to load recipe coverage: {message}",
  },
  basic_material_runtime_charts_failed: {
    zh: "配方覆盖图加载失败，请稍后重试。",
    en: "Failed to load recipe coverage. Please try again later.",
  },
  basic_material_runtime_building_label: {
    zh: "正在构建智能缓存…",
    en: "Building smart cache…",
  },
  basic_material_runtime_building_hint: {
    zh: "正在生成 {budget} 条配方并保存。",
    en: "Generating and saving {budget} recipes.",
  },
  basic_material_runtime_confirm_delete: {
    zh: "确认删除当前组合的智能配方缓存？",
    en: "Delete the smart recipe cache for this combination?",
  },
  basic_material_runtime_candidates_label: {
    zh: "配方数",
    en: "Recipe count",
  },
  basic_material_runtime_inverse_label: {
    zh: "反推精修",
    en: "Inverse refinement",
  },
  basic_material_runtime_enabled: {
    zh: "启用",
    en: "Enabled",
  },
  basic_material_runtime_disabled: {
    zh: "关闭",
    en: "Disabled",
  },
  basic_material_runtime_build_error: {
    zh: "智能缓存构建失败：{message}",
    en: "Smart cache build failed: {message}",
  },
  basic_material_runtime_build_failed: {
    zh: "智能缓存构建失败，请稍后重试。",
    en: "Smart cache build failed. Please try again later.",
  },
  basic_material_runtime_delete_error: {
    zh: "智能缓存删除失败：{message}",
    en: "Smart cache delete failed: {message}",
  },
  basic_material_runtime_delete_failed: {
    zh: "智能缓存删除失败，请稍后重试。",
    en: "Smart cache delete failed. Please try again later.",
  },
  basic_source_kind_label: {
    zh: "颜色源类型",
    en: "Source Kind",
  },
  basic_brand_label: {
    zh: "品牌",
    en: "Brand",
  },
  basic_brand_hint: {
    zh: "选择耗材品牌后，会加载该品牌对应的颜色数据用于配色。",
    en: "Selecting a filament brand loads that brand's color data for color matching.",
  },
  basic_brand_loading: {
    zh: "品牌目录加载中…",
    en: "Loading brands…",
  },
  basic_brand_placeholder: {
    zh: "请选择品牌",
    en: "Select a brand",
  },
  basic_native_brand_placeholder: {
    zh: "请选择品牌",
    en: "Select a brand",
  },
  basic_native_brand_summary_label: {
    zh: "品牌信息",
    en: "Brand Info",
  },
  basic_native_material_label: {
    zh: "材质类型",
    en: "Material Type",
  },
  basic_native_vendor_label: {
    zh: "供应商",
    en: "Vendor",
  },
  basic_native_db_label: {
    zh: "数据库",
    en: "Databases",
  },
  basic_native_db_placeholder: {
    zh: "未选择数据库",
    en: "No databases selected",
  },
  basic_lut_picker_open: {
    zh: "选择 LUT 数据库…",
    en: "Choose LUT databases…",
  },
  basic_lut_picker_change: {
    zh: "更换",
    en: "Change",
  },
  basic_lut_picker_selection_summary: {
    zh: "已选 {count} 个 LUT",
    en: "{count} LUTs selected",
  },
  basic_lut_picker_more_selected: {
    zh: "另 {count} 个",
    en: "+{count} more",
  },
  basic_lut_picker_title: {
    zh: "选择 LUT",
    en: "Choose LUT",
  },
  basic_lut_picker_search_placeholder: {
    zh: "搜索 LUT…",
    en: "Search LUTs…",
  },
  basic_lut_picker_all_groups: {
    zh: "全部色彩模式",
    en: "All color modes",
  },
  basic_lut_picker_no_match: {
    zh: "未找到匹配的 LUT",
    en: "No matching LUTs",
  },
  basic_lut_picker_deselect_all: {
    zh: "清空选择",
    en: "Deselect all",
  },
  basic_lut_picker_confirm: {
    zh: "确认",
    en: "Confirm",
  },
  basic_lut_picker_cancel: {
    zh: "取消",
    en: "Cancel",
  },
  basic_native_db_picker_title: {
    zh: "选择数据库",
    en: "Choose Databases",
  },
  basic_native_db_picker_search_placeholder: {
    zh: "搜索数据库…",
    en: "Search databases…",
  },
  basic_native_db_picker_no_match: {
    zh: "未找到匹配的数据库",
    en: "No matching databases",
  },
  basic_native_mode_label: {
    zh: "动态层模式",
    en: "Layer Mode",
  },
  basic_native_layer_count_label: {
    zh: "层数",
    en: "Layer Count",
  },
  basic_native_layer_count_hint: {
    zh: "叠色使用的打印层数。层数越多能表现的颜色越丰富，但打印时间也越长。可选范围由所选的颜色数据库决定。",
    en: "Number of printed layers used for color blending. More layers allow richer colors but take longer to print. The available range depends on the selected color database.",
  },
  basic_native_mode_placeholder: {
    zh: "请选择支持模式",
    en: "Select a supported mode",
  },
  basic_color_layers_label: {
    zh: "叠色层数",
    en: "Color Layers",
  },
  basic_color_layers_hint: {
    zh: "叠色混合使用的层数。层数越多可表现的颜色越丰富，但打印耗时和耗材消耗也相应增加。",
    en: "Number of layers used for color blending. More layers enable richer colors but increase print time and material consumption.",
  },
  basic_layer_height_label: {
    zh: "叠色层高",
    en: "Layer Height",
  },
  basic_layer_height_hint: {
    zh: "打印时每一层的厚度（毫米）。请选择该色卡（LUT）制作时使用的层高，并在切片软件里设置相同数值，否则颜色会有偏差。",
    en: "Thickness of each printed layer (mm). Choose the layer height the LUT was made with, and use the same value in your slicer — otherwise colors will drift.",
  },
  basic_supported_modes_label: {
    zh: "支持模式",
    en: "Supported Modes",
  },
  basic_model_gate_label: {
    zh: "模型辅助匹配",
    en: "Model-Assisted Matching",
  },
  basic_model_enable: {
    zh: "模型辅助匹配",
    en: "Model-Assisted Matching",
  },
  basic_model_enable_hint: {
    zh: "在数据库配色的基础上，用预测模型补充数据库里没有实测过的颜色组合，通常能让颜色更接近原图。",
    en: "Supplements database color matching with a predictive model that covers combinations not physically measured, usually bringing colors closer to the original image.",
  },
  basic_model_only: {
    zh: "仅模型匹配",
    en: "Model only",
  },
  basic_model_only_hint: {
    zh: "完全用预测模型配色，不使用数据库实测数据。主要用于对比测试模型效果，日常使用建议保持关闭。",
    en: "Uses only the predictive model for color matching, ignoring measured database data. Mainly for testing the model; keep it off for everyday use.",
  },
  basic_model_threshold: {
    zh: "模型阈值",
    en: "Model Threshold",
  },
  basic_model_margin: {
    zh: "模型边距",
    en: "Model Margin",
  },
  basic_model_runtime_defaults_hint: {
    zh: "留空则使用运行时默认值。",
    en: "Leave blank to use runtime defaults.",
  },
  basic_width: {
    zh: "宽度",
    en: "Width",
  },
  basic_width_hint: {
    zh: "打印成品的宽度（毫米）。需在打印机有效打印范围内。",
    en: "Printed output width (in mm). Must be within the printer's effective print area.",
  },
  basic_height: {
    zh: "高度",
    en: "Height",
  },
  basic_height_hint: {
    zh: "打印成品的高度（毫米）。需在打印机有效打印范围内。",
    en: "Printed output height (in mm). Must be within the printer's effective print area.",
  },
  basic_thickness: {
    zh: "底板厚度",
    en: "Base plate thickness",
  },
  basic_thickness_hint: {
    zh: "底板的厚度（毫米）。底板越厚成品越结实，但打印时间和耗材用量也会增加。滑块每格对应一层打印层。",
    en: "Thickness of the base plate (mm). A thicker base is sturdier but takes more time and material to print. Each slider step equals one print layer.",
  },
  basic_backing_infill_density: {
    zh: "底板填充率",
    en: "Base plate infill",
  },
  basic_backing_infill_density_hint: {
    zh: "控制深层背板的填充率，平面拼图也可使用。靠近观赏面的保护区域始终保持 100% 实心；浮雕模式固定为 100%。",
    en: "Controls infill in the deeper backing, including flat puzzles. The protected zone next to the viewing surface always stays 100% solid; relief mode stays at 100%.",
  },
  viewing_face: { zh: "观赏面朝向", en: "Viewing Face" },
  face_down: { zh: "朝下", en: "Face Down" },
  face_up: { zh: "朝上", en: "Face Up" },
  viewing_face_hint: {
    zh: "朝下（推荐）时，图案自动水平镜像，成品正面呈现打印板的光滑或纹理效果。朝上时，图案按原方向打印在顶层，可直接观察图案成形并保留顶面纹理。",
    en: "Face Down (recommended) mirrors the image horizontally and gives the artwork the finish of the build plate. Face Up prints the artwork on top in its original orientation, so the pattern stays visible during printing and takes on the top layer finish.",
  },
  face_double: { zh: "双面打印的正反两面均为观赏面", en: "Both sides are viewing surfaces in double-sided mode." },
  face_fixed_up: { zh: "当前模式将图案打印在顶层，观赏面固定朝上", en: "This mode prints the artwork on top, fixing the viewing face upwards." },
  face_model_surface: { zh: "观赏面由所选模型表面决定", en: "The selected model surface determines the viewing face." },
  basic_structure_mode: {
    zh: "单面/双面打印",
    en: "Single/Double-sided Printing",
  },
  basic_structure_mode_hint: {
    zh: "决定成品的正反面结构：\n• 双面：正反两面都呈现画面，适合挂件、灯片等两面都会被看到的场景。\n• 单面：只有正面有画面，背面是平整底板，打印更快、更省耗材。",
    en: "Controls the front/back structure of the print:\n• Double-sided: the image shows on both sides — good for pendants or light panels viewed from either side.\n• Single-sided: image on the front only, flat base plate on the back — faster and uses less material.",
  },
  basic_modeling_mode: {
    zh: "建模模式",
    en: "Modeling Mode",
  },
  basic_group_input: {
    zh: "导入",
    en: "Import",
  },
  basic_group_color_source: {
    zh: "颜色设置",
    en: "Color Settings",
  },
  basic_group_output_size: {
    zh: "输出尺寸",
    en: "Output Size",
  },
  basic_group_build: {
    zh: "结构与质感",
    en: "Structure",
  },
  basic_block_size_and_base_plate: {
    zh: "尺寸和底板",
    en: "Size and base plate",
  },
  basic_block_structure: {
    zh: "结构",
    en: "Structure",
  },
  basic_block_modeling: {
    zh: "建模",
    en: "Modeling",
  },
  basic_backing_infill_disabled_model_surface: {
    zh: "模型覆面开启时由模型本身决定背衬，填充率不可调整。",
    en: "Model surface mode derives the backing from the model, so infill is not adjustable.",
  },
  basic_backing_infill_disabled_relief: {
    zh: "浮雕模式固定使用 100% 实心填充，填充率不可调整。",
    en: "Relief mode always uses 100% solid infill, so this is not adjustable.",
  },
  basic_structure_mode_disabled_model_surface: {
    zh: "模型覆面只生成单面结构，无法切换结构模式。",
    en: "Model surface mode only produces a single-sided structure.",
  },
  basic_structure_mode_disabled_relief: {
    zh: "浮雕模式只支持单面结构，无法切换结构模式。",
    en: "Relief mode only supports a single-sided structure.",
  },
  basic_structure_mode_disabled_fridge_magnet: {
    zh: "冰箱贴模式只生成单面结构，无法切换结构模式。",
    en: "Fridge magnet mode only produces a single-sided structure.",
  },
  basic_structure_mode_five_color_hint: {
    zh: "5 色扩展模式只支持单面结构。",
    en: "5-color extended mode only supports a single-sided structure.",
  },
  basic_modeling_mode_hint: {
    zh: "决定图片如何变成 3D 模型：\n• 高保真（位图）：忠实还原照片细节，适合绝大多数图片（推荐）。\n• 像素艺术：保留方块像素感，适合像素画、马赛克风格。\n• 矢量图：生成平滑的曲线轮廓，适合 Logo、图标等颜色分明的图形。\n• 验证色卡：生成用于校准颜色的标准色卡，仅在测试耗材颜色时使用。",
    en: "Controls how the image becomes a 3D model:\n• High-Fidelity (Bitmap): faithfully reproduces photo detail — recommended for most images.\n• Pixel Art: keeps the blocky pixel look — for pixel art and mosaic styles.\n• Vector Image: smooth curved outlines — for logos, icons, and flat-color artwork.\n• Color Card: generates a calibration color chart — only for testing filament colors.",
  },
  basic_image_format_error: {
    zh: "仅支持 JPG/JFIF/PNG/SVG/WebP/HEIC 格式",
    en: "Only JPG/JFIF/PNG/SVG/WebP/HEIC formats are supported",
  },
  svg_hole_compensation: {
    zh: "SVG 小洞补偿",
    en: "SVG hole compensation",
  },
  svg_hole_compensation_hint: {
    zh: "按成品尺寸填补画面内部的小孔和细缝，并沿用邻近颜色；预览和生成使用同一张补偿后的画面。不会扩大外轮廓，也不会改写原文件。有意保留的小孔也可能被填上，默认关闭。",
    en: "Fill enclosed small holes and thin gaps at the finished size using a nearby colour. Preview and generation use the same compensated artwork. The outer outline and original file stay unchanged. Intentional small details may also be filled; off by default.",
  },
  svg_hole_compensation_unavailable: {
    zh: "仅适用于 SVG 的矢量模式；批量使用时需全部为 SVG。",
    en: "Available for SVG artwork in Vector mode only; every file in a batch must be SVG.",
  },
  svg_hole_max_area: {
    zh: "补孔面积上限 (mm²)",
    en: "Maximum hole area (mm²)",
  },
  svg_hole_max_area_hint: {
    zh: "小于等于此面积的内部孔洞会被填满。数值越大，填补的孔越多；设为 0 关闭按面积补孔。面积或细缝条件满足任一项即可填补。",
    en: "Fill enclosed holes up to this area. Larger values fill more holes; 0 disables the area criterion. A hole is filled if either the area or thin-gap criterion is met.",
  },
  svg_hole_max_width: {
    zh: "细缝宽度上限 (mm)",
    en: "Maximum thin-gap width (mm)",
  },
  svg_hole_max_width_hint: {
    zh: "补上面积较大但整体狭长的封闭细缝。这里按孔洞面积和周长估算宽度，不是孔洞的最宽处；设为 0 关闭细缝筛选。",
    en: "Fill long, enclosed thin gaps even when their area is larger. Width is estimated from the hole's area and perimeter, not its widest point; 0 disables the thin-gap criterion.",
  },
  svg_hole_compensation_invalid: {
    zh: "SVG 小洞补偿参数无效：面积和宽度必须是大于等于 0 的有限数值。",
    en: "Invalid SVG hole compensation settings: area and width must be finite, non-negative numbers.",
  },
  converter_raw_preview_failed: {
    zh: "RAW 图片预览失败：{error}。请先转换为 PNG/JPG 后再试。",
    en: "RAW image preview failed: {error}. Please convert it to PNG or JPG and try again.",
  },
  converter_image_preview_failed: {
    zh: "图片预览失败：{error}。请转换为 PNG/JPG 后再试。",
    en: "Image preview failed: {error}. Please convert it to PNG or JPG and try again.",
  },
  slicer_download_zip: {
    zh: "下载 ZIP",
    en: "Download ZIP",
  },
  slicer_generate_download_zip: {
    zh: "生成并下载 ZIP",
    en: "Generate & Download ZIP",
  },
  basic_large_format: {
    zh: "大画幅模式",
    en: "Large Format Mode",
  },
  basic_large_format_hint: {
    zh: "把作品分块打印后再拼接，3MF 文件会打包为 ZIP。开启大画幅时会关闭挂件环。",
    en: "Split the artwork into tiles for printing and assembly. The 3MF files are packaged in a ZIP. Turning on Large Format turns off the keychain loop.",
  },
  large_format_warning_native_unavailable: {
    zh: "此 SVG 暂不支持原生大画幅切片，已改用栅格切片。",
    en: "This SVG is not supported by native large-format tiling, so raster tiling was used.",
  },
  large_format_warning_unsupported_features: {
    zh: "此 SVG 含有原生大画幅暂不支持的特性（{features}），已改用栅格切片。",
    en: "This SVG uses features unsupported by native large-format tiling ({features}), so raster tiling was used.",
  },
  large_format_warning_raster_fallback: {
    zh: "本次大画幅 SVG 已改用栅格切片。",
    en: "Raster tiling was used for this large-format SVG.",
  },
  large_format_warning_native_failure: {
    zh: "原生矢量切片生成失败，已自动改用栅格切片。",
    en: "Native vector tiling failed, so raster tiling was used automatically.",
  },
  large_format_partial_result: {
    zh: "仅部分切片生成成功。下载包缺少以下切片：{tiles}。请重新生成这些部分后再拼装。",
    en: "Only some tiles were generated. The download is missing: {tiles}. Generate these tiles again before assembling the model.",
  },
  anycubic_save_copy_fine_layer_notice: {
    zh: "请保留 Lumina 生成的原始 3MF，并直接用它切片和导出 G-code。在 AnycubicSlicerNext 中另存项目后，重开副本可能会恢复系统默认的最低层高，丢失 0.04 mm 等精细层。",
    en: "Keep the original 3MF from Lumina and use it to slice and export G-code. Reopening a copy saved in AnycubicSlicerNext can restore the printer’s default minimum layer height and omit fine layers such as 0.04 mm.",
  },
  coating_stepped_roof_alignment_warning_title: {
    zh: "阶梯顶面镀层存在层高偏差",
    en: "Stepped-roof coating layer deviation",
  },
  coating_stepped_roof_alignment_warning_with_recommendations: {
    zh: "文件已生成，但部分阶梯顶面镀层无法与切片层高精确对齐（目标厚度 {target}，实际偏差 {deviation}）。建议改用 {recommended} 以获得精确对齐。",
    en: "The file is ready, but some stepped top-surface coating roofs cannot align exactly with slicer layers (target {target}, actual deviation {deviation}). Consider using {recommended} for exact alignment.",
  },
  coating_stepped_roof_alignment_warning_no_recommendations: {
    zh: "文件已生成，但部分阶梯顶面镀层无法与切片层高精确对齐（目标厚度 {target}，实际偏差 {deviation}）。请调整镀层厚度或主层高以获得精确对齐。",
    en: "The file is ready, but some stepped top-surface coating roofs cannot align exactly with slicer layers (target {target}, actual deviation {deviation}). Adjust the coating thickness or main layer height for exact alignment.",
  },
  coating_stepped_roof_alignment_warning_generic: {
    zh: "文件已生成，但部分阶梯顶面镀层无法与切片层高精确对齐。请调整镀层厚度或主层高。",
    en: "The file is ready, but some stepped top-surface coating roofs cannot align exactly with slicer layers. Adjust the coating thickness or main layer height.",
  },
  wipe_tower_manual_adjustment_title: {
    zh: "打印前请手动检查摆放",
    en: "Check the layout before printing",
  },
  wipe_tower_manual_adjustment_warning: {
    zh: "文件已生成，可以下载。自动摆放未能确认模型、底边（brim）和擦料塔的安全位置；当前估算会预留完整底边，实际切片可能占用更少空间。模型尺寸、原生工艺和擦料塔均已保留。请在切片软件中检查并手动调整，确认切片通过后再打印。ZIP 中的每个工程都需要分别检查。",
    en: "The file is ready to download. Automatic placement could not verify safe positions for the model, brim and wipe tower. The estimate reserves the full brim allowance; actual slicing may use less space. Model dimensions, native process settings and the tower were preserved. Check and adjust the layout in your slicer, and confirm slicing succeeds before printing. Check each project in a ZIP separately.",
  },
  basic_tile_width: {
    zh: "切片宽度",
    en: "Tile Width",
  },
  basic_tile_width_hint: {
    zh: "大画幅模式下每个切片的宽度（毫米）。切片越小，拼接数量越多。",
    en: "Width of each tile in large format mode (in mm). Smaller tiles result in more pieces to assemble.",
  },
  basic_tile_height: {
    zh: "切片高度",
    en: "Tile Height",
  },
  basic_tile_height_hint: {
    zh: "大画幅模式下每个切片的高度（毫米）。切片越小，拼接数量越多。",
    en: "Height of each tile in large format mode (in mm). Smaller tiles result in more pieces to assemble.",
  },
  basic_large_format_show_tiles: {
    zh: "在预览中显示切割轮廓",
    en: "Show Cut Outline in Preview",
  },
  basic_large_format_show_tiles_hint: {
    zh: "在 3D 预览上用橙色线标出每一块的切割位置，并显示编号（如 R1C2 表示第 1 行第 2 列），编号与压缩包内的 3MF 文件名一致。只影响预览显示，不改变生成结果。",
    en: "Draws orange cut lines over the 3D preview and labels each tile (e.g. R1C2 = row 1, column 2). Labels match the 3MF file names in the ZIP. Preview only; generated files are unchanged.",
  },
  "structure_mode.Double-sided": {
    zh: "双面",
    en: "Double-sided",
  },
  "structure_mode.Single-sided": {
    zh: "单面",
    en: "Single-sided",
  },
  "modeling_mode.high-fidelity": {
    zh: "高保真（位图）",
    en: "High-Fidelity (Bitmap)",
  },
  "modeling_mode.pixel": {
    zh: "像素艺术",
    en: "Pixel Art",
  },
  "modeling_mode.vector": {
    zh: "矢量图",
    en: "Vector Image",
  },
  "modeling_mode.color-card": {
    zh: "验证色卡",
    en: "Color Card",
  },
  adv_quantize_colors: {
    zh: "量化颜色数",
    en: "Quantize Colors",
  },
  adv_quantize_colors_hint: {
    zh: "把图片归纳成多少种颜色再进行配色。数值越大，颜色过渡越细腻，但处理越慢；数值越小，色块越明显，处理越快。仅高保真模式有效，矢量模式下此参数不起作用。",
    en: "How many colors the image is reduced to before color matching. Higher values give smoother color transitions but slower processing; lower values give more visible color blocks and faster processing. Only applies in High-Fidelity mode; has no effect in Vector mode.",
  },
  adv_isolated_pixel_cleanup: {
    zh: "孤立像素清理",
    en: "Isolated Pixel Cleanup",
  },
  adv_isolated_pixel_cleanup_hint: {
    zh: "自动清理配色后画面上零星的孤立杂点（和周围颜色都不一样的单个像素），让色块更干净。只会借用周围已有的颜色，不会产生新颜色。",
    en: "Automatically removes stray isolated dots left after color matching (single pixels that differ from all their neighbors), making color areas cleaner. Only reuses nearby existing colors — never introduces new ones.",
  },
  adv_separate_backing: {
    zh: "分离底板",
    en: "Separate Backing",
  },
  adv_separate_backing_hint: {
    zh: "把底板（通常是白色背景）单独作为一个颜色部件输出，方便在切片软件里对底板单独换色或设置参数。",
    en: "Outputs the base plate (usually the white background) as its own color part, so you can recolor or configure it separately in your slicer.",
  },
  adv_hue_protection: {
    zh: "色相保护",
    en: "Hue Protection",
  },
  adv_hue_protection_hint: {
    zh: "配色时优先保证颜色的色调不跑偏（例如红色不会变成偏橙）。适合颜色丰富、对还原准确度要求高的图片。",
    en: "Prioritizes keeping color tones true during matching (e.g. reds won't drift toward orange). Good for colorful images where color accuracy matters.",
  },
  adv_unlock_quantize: {
    zh: "解锁量化颜色数",
    en: "Unlock quantize ceiling",
  },
  adv_unlock_quantize_hint: {
    zh: "解锁后颜色数量上限从 256 提升到 8192。会明显增加内存占用和处理时间，仅在确有需要时使用。",
    en: "Unlocking raises the color count ceiling from 256 to 8192. This noticeably increases memory use and processing time; enable only when truly needed.",
  },
  adv_unlock_material_layers: {
    zh: "解锁 30 层固定叠色",
    en: "Unlock 30 fixed colour layers",
  },
  adv_unlock_material_layers_hint: {
    zh: "将耗材档案模式的固定叠色层数上限从 10 层提高到 30 层，主要用于 0.04 mm 等细层高打印。更多层数会增加首次预览耗时；关闭后固定层数收回到 10 层。动态叠层始终可选 5–30 层，无需解锁。",
    en: "Raises the fixed material-archive layer limit from 10 to 30, mainly for fine layer heights such as 0.04 mm. More layers increase the first preview time; turning this off caps the fixed count at 10. Dynamic stacking always supports 5–30 layers without unlocking.",
  },
  adv_unlock_material_layers_confirm_title: {
    zh: "解锁 30 层固定叠色？",
    en: "Unlock 30 fixed colour layers?",
  },
  adv_unlock_material_layers_warn_speed: {
    zh: "速度：超过 10 层后，首次预览要先构建求解数据，可能需要几十秒，配置较低的电脑会更久；求解缓存也会占用更多内存和磁盘。",
    en: "Speed: above 10 layers the first preview builds solver data first, which can take tens of seconds (longer on slower computers), and the solver cache uses more memory and disk.",
  },
  adv_unlock_material_layers_warn_raster: {
    zh: "层高：高保真和像素模式的模型固定按 0.08 mm 层高生成。使用 0.04 mm 等其他层高时请用矢量模式，否则颜色会不准。",
    en: "Layer height: High-Fidelity and Pixel modes always build the model at 0.08 mm layers. For other layer heights such as 0.04 mm, use Vector mode, or the colours will be off.",
  },
  adv_unlock_material_layers_warn_lock: {
    zh: "关闭后，超过 10 层的固定层数会收回到 10 层，动态叠层范围保持不变。",
    en: "Turning this off caps the fixed count at 10 layers and keeps the dynamic range unchanged.",
  },
  adv_unlock_material_layers_confirm: {
    zh: "解锁",
    en: "Unlock",
  },
  adv_unlock_material_layers_cancel: {
    zh: "取消",
    en: "Cancel",
  },
  adv_chroma_gate: {
    zh: "暗色彩度门槛",
    en: "Dark Chroma Gate",
  },
  adv_chroma_gate_hint: {
    zh: "控制「色调保护」对暗部的作用范围：只有鲜艳程度低于此值的暗色区域才会被保护。设为 0 对所有暗色生效；数值越大，只保护越暗的阴影。推荐 15。",
    en: "Controls how far hue protection reaches into dark areas: only dark regions less vivid than this value are protected. 0 protects all dark colors; higher values limit it to very dark shadows. Recommended: 15.",
  },
  adv_precise_color_matching: {
    zh: "高精度颜色匹配（实验性功能）",
    en: "Precise Color Matching (Experimental)",
  },
  adv_precise_color_matching_hint: {
    zh: "配色时只使用打印机真正能打出来的颜色，减少成品和屏幕预览之间的色差。处理会稍慢一些，仅在经典 LUT 模式下有效。",
    en: "Restricts color matching to colors your printer can actually produce, reducing the gap between the print and the on-screen preview. Slightly slower; only effective in Classic LUT mode.",
  },
  adv_hue_protection_disabled_hint: {
    zh: "高精度匹配开启时，色相保护已被接管，无需手动启用。",
    en: "Hue protection is automatically handled when high-precision matching is enabled; no need to enable manually.",
  },
  adv_hue_protection_dynamic_hint: {
    zh: "动态有效叠层模式由精确 CIEDE2000 统一评分，色相保护和暗色彩度修正不会参与计算。",
    en: "Dynamic effective-layer mode is scored entirely by exact CIEDE2000; hue protection and dark-chroma adjustments are not applied.",
  },
  adv_hue_protection_dynamic_status: {
    zh: "动态叠层模式下，色相保护和暗色彩度修正不可用。",
    en: "Hue protection and dark-chroma adjustments are unavailable in dynamic-layer mode.",
  },
  adv_hue_protection_disabled_status: {
    zh: "高精度匹配已接管色相保护，无需手动启用。",
    en: "High-precision matching handles hue protection automatically; no manual setting is needed.",
  },
  adv_auto_dynamic_range: {
    zh: "自动动态范围（实验性功能）",
    en: "Auto Dynamic Range (Experimental)",
  },
  adv_auto_dynamic_range_hint: {
    zh: "自动把图片的明暗范围调整到耗材实际能打出来的范围内，避免高光一片死白、阴影一片死黑，同时尽量保留画面的对比度。",
    en: "Automatically fits the image's brightness range to what your filaments can actually reproduce, preventing blown-out highlights and crushed shadows while preserving as much contrast as possible.",
  },
  adv_high_precision_3d_preview: {
    zh: "3D高精度颜色预览",
    en: "High-precision 3D colour preview",
  },
  adv_high_precision_3d_preview_hint: {
    zh: "让 3D 预览显示更多颜色、更接近成品效果，尤其能避免少量出现的颜色被合并成灰色。代价是生成预览和网页渲染会变慢。不影响最终打印文件。",
    en: "Shows more colors in the 3D preview so it looks closer to the final print, especially preventing rare colors from being merged into gray. Preview generation and rendering get slower. Does not affect the exported print file.",
  },
  relief_heightmap_generate_requires_upload: {
    zh: "请先上传高度图并获取高度映射后再生成",
    en: "Upload a heightmap and generate its height mapping before generating the model.",
  },
  outline_width: {
    zh: "外轮廓厚度",
    en: "Outline Width",
  },
  cloisonne_wire_source: {
    zh: "金丝来源",
    en: "Wire Source",
  },
  wire_map_clear: { zh: "清除", en: "Clear" },
  wire_map_invert: { zh: "黑底白线反色", en: "Invert light-on-dark lines" },
  wire_map_required: { zh: "请先上传掐丝图，再生成模型。", en: "Upload a wire map before generating." },
  wire_map_upload_failed: { zh: "掐丝图上传失败，请重新选择文件。", en: "Wire map upload failed. Select the file again." },
  wire_map_clear_failed: { zh: "清除失败，请重试。", en: "Could not clear the wire map. Try again." },
  cloisonne_fill_mode: {
    zh: "填釉工艺",
    en: "Fill Craft",
  },
  cloisonne_enamel_mode: {
    zh: "釉面着色",
    en: "Enamel Shading",
  },
  cloisonne_wire_profile: {
    zh: "金丝截面",
    en: "Wire Profile",
  },
  cloisonne_wire_width: {
    zh: "金属丝宽度",
    en: "Wire Width",
  },
  cloisonne_wire_height: {
    zh: "凸丝高度",
    en: "Wire Height",
  },
  cloisonne_wip: {
    zh: "此功能正在施工中，部分效果可能不完整",
    en: "This feature is under construction, some effects may be incomplete",
  },
  adv_backing_output: { zh: "背板输出", en: "Backing output" },
  adv_backing_output_same: { zh: "同一工程", en: "Same project" },
  adv_backing_output_separate: { zh: "独立分盘工程（ZIP）", en: "Independent plate projects (ZIP)" },
  adv_backing_output_hint: { zh: "保留原尺寸，模型和背板各输出一个 3MF。解压后分别打开切片，检查模型、底边（brim）和擦料塔的位置。", en: "Keeps the original size and writes one 3MF each for the model and backing. Unzip and slice each project separately, checking the model, brim and wipe tower positions." },
  adv_backing_output_unavailable: { zh: "独立背板工程用于单面、无浮雕的单模型导出。当前模式请使用同一工程或现有分块输出。", en: "Independent backing projects support a single-sided model without relief. Use the same project or the existing tile workflow for this mode." },
  coating_height: {
    zh: "透明镀层高度",
    en: "Transparent Coating Height",
  },
  loop_width: {
    zh: "环宽度",
    en: "Loop Width",
  },
  loop_length: {
    zh: "环长度",
    en: "Loop Length",
  },
  loop_angle: {
    zh: "旋转角度",
    en: "Rotation Angle",
  },
  loop_position_preset: {
    zh: "位置预设",
    en: "Position Preset",
  },
  loop_offset_x: {
    zh: "X 偏移",
    en: "X Offset",
  },
  loop_offset_y: {
    zh: "Y 偏移",
    en: "Y Offset",
  },
  loop_preset_top_center: {
    zh: "上中",
    en: "Top Center",
  },
  loop_preset_top_left: {
    zh: "左上",
    en: "Top Left",
  },
  loop_preset_top_right: {
    zh: "右上",
    en: "Top Right",
  },
  loop_preset_left_center: {
    zh: "左中",
    en: "Left Center",
  },
  loop_preset_right_center: {
    zh: "右中",
    en: "Right Center",
  },
  loop_preset_bottom_center: {
    zh: "下中",
    en: "Bottom Center",
  },
  action_upload_hint: {
    zh: "请先上传图片并选择 LUT",
    en: "Please upload an image and select a LUT first",
  },
  action_upload_image_hint: {
    zh: "请先上传图片",
    en: "Please upload an image first",
  },
  action_select_lut_hint: {
    zh: "请先选择 LUT",
    en: "Please select a LUT first",
  },
  action_upload_hint_material: {
    zh: "请先上传图片并选择耗材",
    en: "Please upload an image and select materials first",
  },
  action_select_material_hint: {
    zh: "请先选择耗材",
    en: "Please select materials first",
  },
  action_upload_hint_native: {
    zh: "请先上传图片并选择品牌和数据库",
    en: "Please upload an image and select a brand and databases first",
  },
  action_select_native_hint: {
    zh: "请先选择品牌和数据库",
    en: "Please select a brand and databases first",
  },
  action_batch_upload_hint: {
    zh: "请先添加图片并选择 LUT",
    en: "Please add images and select a LUT first",
  },
  action_batch_upload_hint_material: {
    zh: "请先添加图片并选择耗材",
    en: "Please add images and select materials first",
  },
  action_batch_upload_hint_native: {
    zh: "请先添加图片并选择品牌和数据库",
    en: "Please add images and select a brand and databases first",
  },
  action_batch_custom_template_unsupported: {
    zh: "批量生成需要使用内置打印配置",
    en: "Batch generation requires a built-in print configuration",
  },
  action_batch_use_builtin_configuration: {
    zh: "本工程改用内置配置",
    en: "Use the built-in configuration for this project",
  },
  action_preview: {
    zh: "预览",
    en: "Preview",
  },
  action_generate: {
    zh: "生成",
    en: "Generate",
  },
  action_sync_editor_commit: {
    zh: "同步编辑提交状态",
    en: "Sync edit commit status",
  },
  action_sync_editor_commit_hint: {
    zh: "上一次编辑的提交结果暂时未知。同步前请不要重复提交或生成。",
    en: "The previous edit has an unknown commit result. Sync it before editing or generating again.",
  },
  action_color_card: {
    zh: "生成色卡",
    en: "Color Card",
  },
  action_color_card_loading: {
    zh: "色卡生成中…",
    en: "Generating Card…",
  },
  action_color_card_title: {
    zh: "验证色卡",
    en: "Validation Color Card",
  },
  action_color_card_desc: {
    zh: "从当前调色板生成可打印的色卡 3MF，用于在打印机上验证颜色准确性。",
    en: "Generate a printable colour swatch 3MF from the current palette to verify colour accuracy on your printer.",
  },
  action_batch_generate: {
    zh: "批量生成",
    en: "Batch Generate",
  },
  action_preview_alt: {
    zh: "预览结果",
    en: "Preview result",
  },
  action_view_layers: {
    zh: "查看分层",
    en: "View Layers",
  },
  action_layers_loading: {
    zh: "加载分层...",
    en: "Loading layers...",
  },
  loading_witty_1: {
    zh: "正在折叠高维空间...",
    en: "Folding higher dimensions...",
  },
  loading_witty_2: {
    zh: "正在为打印床预热赛博能量...",
    en: "Preheating cyber energy for the print bed...",
  },
  loading_witty_3: {
    zh: "正在提炼像素点中的灵魂...",
    en: "Extracting souls from pixels...",
  },
  loading_witty_4: {
    zh: "正在拼接彩色多边形...",
    en: "Splicing colorful polygons...",
  },
  loading_witty_5: {
    zh: "正在向打印机注入魔法...",
    en: "Injecting magic into the printer...",
  },
  loading_witty_6: {
    zh: "正在打磨 3MF 积木块...",
    en: "Polishing 3MF building blocks...",
  },
  loading_witty_7: {
    zh: "正在从异世界召唤材质...",
    en: "Summoning textures from another world...",
  },
  loading_witty_8: {
    zh: "正在计算光子跳跃轨道...",
    en: "Calculating photon jump trajectories...",
  },
  loading_witty_9: {
    zh: "不要走开，马上渲染完毕...",
    en: "Hold on, rendering almost complete...",
  },
  loading_witty_10: {
    zh: "请给您的喷嘴一点准备时间...",
    en: "Please give your nozzle some time to prepare...",
  },
  loading_witty_11: {
    zh: "正在校准多发混合挤出机...",
    en: "Calibrating multi-color mixing extruder...",
  },
  loading_witty_12: {
    zh: "正在清理虚拟构建底板...",
    en: "Cleaning virtual build plate...",
  },
  loading_witty_13: {
    zh: "正在熔化高精度的数字耗材...",
    en: "Melting high-precision digital filament...",
  },
  loading_witty_14: {
    zh: "正在挤出完美的底层裙边...",
    en: "Extruding the perfect base skirt...",
  },
  loading_witty_15: {
    zh: "正在规划 G 代码的最优路径...",
    en: "Planning optimal G-code paths...",
  },
  loading_witty_16: {
    zh: "正在调教步进电机的脾气...",
    en: "Tuning the temper of stepper motors...",
  },
  loading_witty_17: {
    zh: "正在精心填充网格内部...",
    en: "Carefully infilling the mesh interior...",
  },
  loading_witty_18: {
    zh: "预热虚拟喷头至 210°C 中...",
    en: "Preheating virtual nozzle to 210°C...",
  },
  loading_witty_19: {
    zh: "正在生成仿生有机树状支撑...",
    en: "Generating bionic organic tree supports...",
  },
  loading_witty_20: {
    zh: "正在抹平第一层讨厌的大象腿...",
    en: "Smoothing the annoying first layer elephant foot...",
  },
  loading_witty_21: {
    zh: "超级风扇启动，冷却悬垂区域...",
    en: "Superfan activated, cooling overhangs...",
  },
  loading_witty_22: {
    zh: "正在计算桥接的完美抛物线...",
    en: "Calculating the perfect parabola for bridging...",
  },
  loading_witty_23: {
    zh: "正在对层叠颜色进行魔法混合...",
    en: "Magically blending stacked layers of colors...",
  },
  loading_witty_24: {
    zh: "正在宇宙中寻找丢失的 Z 轴原点...",
    en: "Searching the universe for the lost Z-axis origin...",
  },
  loading_witty_25: {
    zh: "正在安抚打滑的挤出机齿轮...",
    en: "Pacifying slipping extruder gears...",
  },
  loading_witty_26: {
    zh: "为模型注入强防翘边附着力...",
    en: "Injecting anti-warping adhesion into the model...",
  },
  loading_witty_27: {
    zh: "正在用微波清理喷嘴上的拉丝...",
    en: "Microwaving stringing residue off the nozzle...",
  },
  loading_witty_28: {
    zh: "正在将您的灵感切片成一层层...",
    en: "Slicing your inspiration layer by layer...",
  },
  loading_witty_29: {
    zh: "为调色盘补充一点赛博朋克墨水...",
    en: "Refilling cyberpunk ink for the palette...",
  },
  loading_witty_30: {
    zh: "正在进行一百万次色彩碰撞测试...",
    en: "Conducting an intense color collision test...",
  },
  loading_witty_31: {
    zh: "正在把二维像素用力吹成三维...",
    en: "Blowing 2D pixels vigorously into 3D...",
  },
  loading_witty_32: {
    zh: "构建坚不可摧的 3D 底层网格中...",
    en: "Building indestructible 3D base grids...",
  },
  loading_witty_33: {
    zh: "熨平顶层，让它像镜面一样反光...",
    en: "Ironing top layers until they shine like mirrors...",
  },
  loading_witty_34: {
    zh: "正在从虚空深渊中召唤支撑材料...",
    en: "Summoning support structures from the void abyss...",
  },
  loading_witty_35: {
    zh: "正在解构庞大的彩色三维点云矩阵...",
    en: "Deconstructing massive colorful 3D matrices...",
  },
  loading_witty_36: {
    zh: "正在为立体模型注入引力波形...",
    en: "Injecting gravitational waveforms into 3D models...",
  },
  loading_witty_37: {
    zh: "调色中...不，是在重新发明颜色...",
    en: "Calibrating colors... no, reinventing colors...",
  },
  loading_witty_38: {
    zh: "正在为您一砖一瓦搭建浮雕世界...",
    en: "Building a relief world for you, brick by brick...",
  },
  loading_witty_39: {
    zh: "正在拿针线缝补模型的破损多边形...",
    en: "Darning the broken polygons of your model...",
  },
  loading_witty_40: {
    zh: "Lumina 工作室正在为您打印一个好心情...",
    en: "Lumina Studio is printing a good mood for you...",
  },
  action_layers_title: {
    zh: "分层预览",
    en: "Layer Preview",
  },
  action_optical_layer_number: { zh: "光学层 {layer}", en: "Optical layer {layer}" },
  action_layer_session_expired: {
    zh: "分层图会话已过期。请重新运行预览以生成新的分层图。",
    en: "The layer preview session has expired. Run the preview again to rebuild the layer images.",
  },
  action_optical_layer_direction: {
    zh: "光学层从观看面向底板编号。观看面朝下时按此顺序打印，朝上时反序打印。",
    en: "Optical layers are numbered from the viewing face towards the backing. They print in this order face down, and in reverse order face up.",
  },
  action_layer_nth: {
    zh: "第",
    en: "Layer ",
  },
  action_layer_unit: {
    zh: "层",
    en: "",
  },
  action_layer_prev: {
    zh: "上一层",
    en: "Prev",
  },
  action_layer_next: {
    zh: "下一层",
    en: "Next",
  },
  bed_size_label: {
    zh: "打印机热床",
    en: "Printer Bed",
  },
  bed_size_hint: {
    zh: "这里显示“设置”中的打印机型号和热床尺寸，与左侧选择的 LUT 品牌相互独立。",
    en: "This shows the printer model and bed size from Settings. It is independent of the selected LUT brand.",
  },
  bed_size_hint_aria: {
    zh: "查看打印机热床说明",
    en: "Show printer bed help",
  },
  bed_size_change: {
    zh: "更改",
    en: "Change",
  },
  bed_size_change_aria: {
    zh: "在设置中更改打印机",
    en: "Change printer in Settings",
  },
  bed_size_loading: {
    zh: "加载中...",
    en: "Loading...",
  },
  bed_size_placeholder: {
    zh: "选择热床尺寸...",
    en: "Select bed size...",
  },
  palette_no_data: {
    zh: "暂无调色板数据，请先完成预览",
    en: "No palette data. Please generate a preview first.",
  },
  palette_quantized: {
    zh: "量化色",
    en: "Quantized",
  },
  palette_matched: {
    zh: "匹配色",
    en: "Matched",
  },
  palette_replaced_label: {
    zh: "替换色",
    en: "Replaced",
  },
  palette_dynamic_actual_layers: {
    zh: "实际层数",
    en: "Actual layers",
  },
  palette_dynamic_saved_layers: {
    zh: "节省层数",
    en: "Layers saved",
  },
  palette_dynamic_selected_delta_e00: {
    zh: "当前 ΔE00",
    en: "Selected ΔE00",
  },
  palette_dynamic_fixed_delta_e00: {
    zh: "固定最大层数 ΔE00",
    en: "Fixed-max ΔE00",
  },
  palette_dynamic_best_delta_e00: {
    zh: "范围最佳 ΔE00",
    en: "Range-best ΔE00",
  },
  palette_dynamic_sacrifice: {
    zh: "容差损失",
    en: "Tolerance loss",
  },
  palette_dynamic_benefit_title: {
    zh: "全图层数收益",
    en: "Whole-image layer benefit",
  },
  palette_dynamic_benefit_scope_automatic: {
    zh: "仅自动求解区域（{count} 像素）",
    en: "Automatic-solver region only ({count} pixels)",
  },
  palette_dynamic_benefit_layer: {
    zh: "{count} 层",
    en: "{count} layers",
  },
  palette_dynamic_benefit_mean: {
    zh: "平均 ΔE00 {value}",
    en: "Mean ΔE00 {value}",
  },
  palette_dynamic_benefit_baseline: {
    zh: "起始层数",
    en: "Starting layer count",
  },
  palette_dynamic_benefit_no_improvement: {
    zh: "无改善",
    en: "No improvement",
  },
  palette_dynamic_benefit_marginal: {
    zh: "边际改善 {value}",
    en: "Marginal gain {value}",
  },
  palette_undo: {
    zh: "撤销",
    en: "Undo",
  },
  palette_clear_remaps: {
    zh: "清空替换",
    en: "Clear Remaps",
  },
  palette_redo: {
    zh: "重做",
    en: "Redo",
  },
  palette_clear_selection: {
    zh: "全不选",
    en: "Select none",
  },
  palette_selection_blink: {
    zh: "选区闪烁",
    en: "Blink selection",
  },
  palette_selection_blink_title: {
    zh: "让当前选区整体呼吸闪烁：浅色区块变暗，深色区块发白；仅前端显示，不重新生成预览",
    en: "Make the selected region pulse: light regions darken, dark regions brighten, without regenerating preview",
  },
  palette_group_history: {
    zh: "历史",
    en: "History",
  },
  palette_group_mode: {
    zh: "选择工具",
    en: "Selection tools",
  },
  palette_group_free: {
    zh: "自由色",
    en: "Free Color",
  },
  palette_group_recipe: {
    zh: "配方",
    en: "Recipe",
  },
  palette_list_label: {
    zh: "调色板颜色列表",
    en: "Palette color list",
  },
  lut_grid_loading: {
    zh: "正在更新预览...",
    en: "Updating preview...",
  },
  lut_grid_select_lut: {
    zh: "请先选择 LUT 以加载可用颜色",
    en: "Select a LUT to load available colors",
  },
  material_picker_title: {
    zh: "耗材可达色",
    en: "Achievable colors",
  },
  material_picker_hint: {
    zh: "输入或选取目标颜色，系统会根据当前耗材求解出最接近的 20 个可达色。",
    en: "Pick a target color — the solver returns the 20 closest achievable colors for the current materials.",
  },
  material_picker_target_label: {
    zh: "目标颜色",
    en: "Target color",
  },
  material_picker_target_placeholder: {
    zh: "#RRGGBB",
    en: "#RRGGBB",
  },
  material_picker_submit: {
    zh: "生成建议",
    en: "Suggest colors",
  },
  material_picker_loading: {
    zh: "正在为目标色求解可达色...",
    en: "Solving achievable colors for the target...",
  },
  material_picker_empty: {
    zh: "输入目标颜色后生成可达色建议。",
    en: "Enter a target color to get achievable suggestions.",
  },
  material_picker_error: {
    zh: "求解失败：{message}",
    en: "Failed: {message}",
  },
  material_picker_no_material: {
    zh: "请先在「耗材档案」下选择至少一个耗材。",
    en: 'Select at least one material under "Material Archive" first.',
  },
  material_picker_suggestion_tooltip: {
    zh: "{hex} · ΔE={delta} · 配方 {recipe}",
    en: "{hex} · ΔE={delta} · recipe {recipe}",
  },
  material_picker_source_cache: {
    zh: "缓存命中（毫秒级返回）",
    en: "Cache hit (millisecond response)",
  },
  material_picker_source_runtime: {
    zh: "运行时命中（适合大耗材组合）",
    en: "Runtime hit (large-palette solve)",
  },
  material_picker_source_mitm: {
    zh: "MITM 实时求解（构建持久化缓存可显著加速）",
    en: "MITM live solve (build a persisted cache to accelerate)",
  },
  material_picker_result_count: {
    zh: "共 {count} 个可达色建议",
    en: "{count} achievable colors",
  },
  material_picker_delta_e_label: {
    zh: "ΔE{value}",
    en: "ΔE{value}",
  },
  gradient_groups_empty: {
    zh: "未检测到海带纹渐变。",
    en: "No banding gradients detected.",
  },
  lut_grid_total_colors: {
    zh: "共 {total} 色，显示 {visible} 色",
    en: "{total} colors, showing {visible}",
  },
  lut_grid_selected: {
    zh: "已选中",
    en: "Selected",
  },
  lut_grid_search_placeholder_short: {
    zh: "搜索 HEX / RGB 颜色...",
    en: "Search HEX / RGB...",
  },
  lut_grid_hue_all_short: {
    zh: "全部",
    en: "All",
  },
  lut_grid_hue_fav_short: {
    zh: "收藏",
    en: "Favorites",
  },
  lut_grid_hue_red_short: {
    zh: "红",
    en: "Red",
  },
  lut_grid_hue_orange_short: {
    zh: "橙",
    en: "Orange",
  },
  lut_grid_hue_yellow_short: {
    zh: "黄",
    en: "Yellow",
  },
  lut_grid_hue_green_short: {
    zh: "绿",
    en: "Green",
  },
  lut_grid_hue_cyan_short: {
    zh: "青",
    en: "Cyan",
  },
  lut_grid_hue_blue_short: {
    zh: "蓝",
    en: "Blue",
  },
  lut_grid_hue_purple_short: {
    zh: "紫",
    en: "Purple",
  },
  lut_grid_hue_neutral_short: {
    zh: "中性",
    en: "Neutral",
  },
  lut_grid_recommendations: {
    zh: "推荐替换色",
    en: "Recommended Replacements",
  },
  lut_grid_used_in_image: {
    zh: "图中使用",
    en: "Used in image",
  },
  lut_grid_other_available: {
    zh: "其他可用",
    en: "Other available",
  },
  lut_grid_all_available: {
    zh: "全部可用",
    en: "All available",
  },
  lut_grid_no_match: {
    zh: "无匹配颜色",
    en: "No matching colors",
  },
  lut_grid_color_label: {
    zh: "颜色 {hex}",
    en: "Color {hex}",
  },
  lut_grid_color_fav: {
    zh: "已收藏",
    en: "Favorited",
  },
  lut_grid_dblclick_fav: {
    zh: "双击收藏",
    en: "Double-click to favorite",
  },
  lut_grid_dblclick_unfav: {
    zh: "双击取消收藏",
    en: "Double-click to unfavorite",
  },
  lut_grid_mode_swatch: {
    zh: "色块",
    en: "Swatch",
  },
  lut_grid_mode_card: {
    zh: "色卡",
    en: "Card",
  },
  lut_grid_card_a: {
    zh: "色卡 A",
    en: "Card A",
  },
  lut_grid_card_b: {
    zh: "色卡 B",
    en: "Card B",
  },
  lut_grid_card_label: {
    zh: "色卡 {card}",
    en: "Card {card}",
  },
  replace_confirm_btn: {
    zh: "确认替换",
    en: "Confirm Replace",
  },
  replace_cancel_btn: {
    zh: "取消",
    en: "Cancel",
  },
  replace_preview_label: {
    zh: "替换预览",
    en: "Replace Preview",
  },
  upload_drag_hint: {
    zh: "拖拽图片或点击上传",
    en: "Drag & drop image or click to upload",
  },
  upload_unified_hint: {
    zh: "拖拽图片或 Lumina 项目文件",
    en: "Drop images or a Lumina project file",
  },
  upload_unified_multiselect_hint: {
    zh: "（图片支持多选）",
    en: "(images support multi-select)",
  },
  upload_tap_to_change: {
    zh: "点击更换或追加",
    en: "Change or add",
  },
  upload_replace_current: {
    zh: "更换当前图片",
    en: "Replace current image",
  },
  upload_unified_aria: {
    zh: "拖拽图片或 Lumina 项目文件",
    en: "Drop images or a Lumina project file",
  },
  upload_add_more: {
    zh: "添加更多图片",
    en: "Add more images",
  },
  upload_file_count: {
    zh: "已选 {count} 个文件",
    en: "{count} files selected",
  },
  upload_file_list_label: {
    zh: "已选文件列表",
    en: "Selected files list",
  },
  upload_delete_file: {
    zh: "删除 {name}",
    en: "Delete {name}",
  },
  upload_file_list_truncated: {
    zh: "还有 {count} 个文件已加入批量队列，未在这里展开显示。",
    en: "{count} more files are in the batch queue and are not expanded here.",
  },
  zoom_reset: {
    zh: "重置缩放",
    en: "Reset Zoom",
  },
  batch_success: {
    zh: "成功",
    en: "Success",
  },
  batch_total: {
    zh: "总计",
    en: "Total",
  },
  batch_failed: {
    zh: "失败",
    en: "Failed",
  },
  batch_download_zip: {
    zh: "下载 ZIP",
    en: "Download ZIP",
  },
  batch_download_zip_aria: {
    zh: "下载 ZIP 文件",
    en: "Download ZIP file",
  },
  batch_failed_files: {
    zh: "失败文件：",
    en: "Failed files:",
  },
  batch_failed_list_label: {
    zh: "失败文件列表",
    en: "Failed files list",
  },
  "batch.itemError.conversionFailed": {
    zh: "这个文件无法转换。请重新上传该文件，或查看服务端日志了解详情。",
    en: "This file could not be converted. Re-upload it or check the server log for details.",
  },
  "batch.download.mergedThreemf": {
    zh: "下载批量 3MF",
    en: "Download batch 3MF",
  },
  "batch.warnings.mergeUnavailable.body": {
    zh: "合并未完成，已生成的单件仍可下载。请分别导入切片软件。",
    en: "The merge could not finish. Download the completed models below and import them into your slicer individually.",
  },
  "batch.warnings.plateOverflow.title": {
    zh: "部分模型超出热床范围",
    en: "Some models extend beyond the print bed",
  },
  "batch.warnings.plateOverflow.body": {
    zh: "部分模型可能超出热床范围，请在切片软件中调整。",
    en: "Some models may extend beyond the print bed; please adjust them in the slicer.",
  },
  "batch.warnings.previewLimited.body": {
    zh: "批量 3MF 已包含全部成功模型；3D 预览会按当前热床尺寸自动显示可容纳的前若干个模型。",
    en: "The batch 3MF includes every successful model; the 3D preview automatically shows the first models that fit on the current print bed.",
  },
  "batch.warnings.wipeTowerManual.title": {
    zh: "打印前必须手动调整擦料塔",
    en: "Manual wipe tower adjustment required",
  },
  "batch.warnings.wipeTowerManual.body": {
    zh: "批量 3MF 已继续生成，但全部模型与擦料塔无法在所选热床上同时安全摆放。Lumina 没有缩小模型，也没有关闭擦料塔；请务必在切片软件中手动调整后再打印。",
    en: "The batch 3MF was generated, but the full model group and wipe tower cannot fit safely on the selected bed. Lumina did not scale the models or disable the tower; adjust them manually in the slicer before printing.",
  },
  slicer_open_in: {
    zh: "在 {name} 中打开",
    en: "Open in {name}",
  },
  slicer_generate_open_in: {
    zh: "生成并在 {name} 中打开",
    en: "Generate & open in {name}",
  },
  slicer_download_3mf: {
    zh: "下载 3MF",
    en: "Download 3MF",
  },
  slicer_generate_download: {
    zh: "生成并下载",
    en: "Generate & Download",
  },
  slicer_generate_download_3mf: {
    zh: "生成并下载 3MF",
    en: "Generate & Download 3MF",
  },
  slicer_download_failed: {
    zh: "下载文件暂时无法读取，请重新生成后再试。",
    en: "The download file could not be read. Regenerate it and try again.",
  },
  slicer_detecting: {
    zh: "正在检测切片软件...",
    en: "Detecting slicers...",
  },
  slicer_not_detected: {
    zh: "未检测到切片软件，仍可下载 3MF 文件。",
    en: "No slicer detected. You can still download the 3MF file.",
  },
  slicer_toggle_list: {
    zh: "切换切片软件列表",
    en: "Toggle slicer list",
  },
  slicer_output_hint: {
    zh: "生成后可直接在已检测到的切片软件中打开，也可以下载 3MF；大画幅任务会下载 ZIP。",
    en: "Open the generated model in a detected slicer or download the 3MF; large-format jobs download a ZIP.",
  },
  slicer_preferred_mismatch: {
    zh: "当前导出格式为 {expected}，但操作栏启动目标是 {actual}",
    en: "Current export format targets {expected}, but the action bar is set to {actual}",
  },
  slicer_preferred_missing: {
    zh: "未检测到 {name}，仍可下载 3MF 文件后手动打开。",
    en: "{name} was not detected. You can still download the 3MF file and open it manually.",
  },
  crop_modal_title: {
    zh: "裁切与旋转",
    en: "Crop & Rotate",
  },
  crop_modal_rotate_left: {
    zh: "向左旋转 90°",
    en: "Rotate left 90°",
  },
  crop_modal_rotate_right: {
    zh: "向右旋转 90°",
    en: "Rotate right 90°",
  },
  crop_modal_svg_rotation_only: {
    zh: "SVG 图片支持旋转，保留原始矢量内容。",
    en: "SVG images support rotation while preserving their vector content.",
  },
  crop_modal_close: {
    zh: "关闭",
    en: "Close",
  },
  crop_modal_original: {
    zh: "原图",
    en: "Original",
  },
  crop_modal_selection: {
    zh: "选区",
    en: "Selection",
  },
  crop_modal_free: {
    zh: "自由",
    en: "Free",
  },
  crop_modal_use_original: {
    zh: "使用原图",
    en: "Use Original",
  },
  crop_modal_confirm: {
    zh: "应用更改",
    en: "Apply Changes",
  },
  five_color_title: {
    zh: "五色配方查询",
    en: "Five-Color Recipe Query",
  },
  five_color_desc: {
    zh: "从基础色中选出配方颜色并查询叠层后的结果色，适合快速验证色片配方。",
    en: "Pick base colors and query the blended result to validate layered color recipes quickly.",
  },
  five_color_result_hex: {
    zh: "Hex",
    en: "Hex",
  },
  five_color_result_rgb: {
    zh: "RGB",
    en: "RGB",
  },
  five_color_result_row: {
    zh: "行号",
    en: "Row",
  },
  five_color_result_source: {
    zh: "来源",
    en: "Source",
  },
  five_color_result_color: {
    zh: "结果颜色 {hex}",
    en: "Result color {hex}",
  },
  five_color_selected: {
    zh: "已选颜色 {n}: {name}",
    en: "Selected color {n}: {name}",
  },
  five_color_slot_empty: {
    zh: "颜色槽 {n}: 空",
    en: "Color slot {n}: empty",
  },
  widget_error: {
    zh: "组件出错",
    en: "Widget error",
  },
  widget_retry: {
    zh: "重试",
    en: "Retry",
  },
  widget_expand: {
    zh: "展开",
    en: "Expand",
  },
  widget_collapse: {
    zh: "折叠",
    en: "Collapse",
  },
  wiki_tooltip_link: {
    zh: "查看 Wiki 详情 ↗",
    en: "View Wiki Details ↗",
  },
  "vec.image_decode_failed": {
    zh: "无法读取图片。请从原图重新导出 PNG 后再试。",
    en: "The image could not be read. Please re-export the original as PNG and try again.",
  },
  "vec.svg_input_hint": {
    zh: "SVG 已经是矢量图，请在「图像转换」中直接上传。",
    en: "SVG is already a vector format. Upload this file directly in Converter.",
  },
  "vec.detail_level_enable": {
    zh: "启用统一细节控制",
    en: "Enable Unified Detail Control",
  },
  "vec.no_image": {
    zh: "请先上传图片",
    en: "Please upload an image first",
  },
  app_logo_alt: {
    zh: "Lumina Studio 标志",
    en: "Lumina Studio logo",
  },
  common_preview_alt: {
    zh: "预览图片",
    en: "Preview image",
  },
  common_unit_mm: {
    zh: "毫米",
    en: "mm",
  },
  common_pagination_label: {
    zh: "分页",
    en: "Pagination",
  },
  common_pagination_prev: {
    zh: "上一页",
    en: "Previous",
  },
  common_pagination_next: {
    zh: "下一页",
    en: "Next",
  },
  common_pagination_page: {
    zh: "第 {page} 页",
    en: "Page {page}",
  },
  common_pagination_jump: {
    zh: "前往",
    en: "Go to",
  },
  common_pagination_total_pages: {
    zh: "页，共 {count} 页",
    en: "of {count}",
  },
  common_unit_px: {
    zh: "像素",
    en: "px",
  },
  crop_modal_axis_x: {
    zh: "X 轴",
    en: "X",
  },
  crop_modal_axis_y: {
    zh: "Y 轴",
    en: "Y",
  },
  action_zoom_icon: {
    zh: "缩放",
    en: "Zoom",
  },
  action_layer_prev_arrow: {
    zh: "<",
    en: "<",
  },
  action_layer_next_arrow: {
    zh: ">",
    en: ">",
  },
  action_close_overlay: {
    zh: "关闭预览",
    en: "Close preview",
  },
  action_close_icon: {
    zh: "✕",
    en: "✕",
  },
  five_color_error_close_icon: {
    zh: "✕",
    en: "✕",
  },
  share_card_footer_caption: {
    zh: "Lumina 2.0 可直接导入本图片生成",
    en: "Import this image directly into Lumina 2.0 to recreate",
  },
  recipe_export_btn: {
    zh: "导出分享卡",
    en: "Export Share Card",
  },
  recipe_export_sidecar_btn: {
    zh: "保存项目",
    en: "Save Project",
  },
  recipe_export_loading: {
    zh: "正在导出...",
    en: "Exporting...",
  },
  recipe_export_success: {
    zh: "分享卡已保存",
    en: "Share card saved",
  },
  recipe_export_error: {
    zh: "导出失败：{error}",
    en: "Export failed: {error}",
  },
  recipe_export_error_no_image: {
    zh: "请先载入图片。",
    en: "Load an image first.",
  },
  recipe_export_error_no_preview: {
    zh: "请先生成预览后再导出。",
    en: "Generate a preview before exporting.",
  },
  recipe_export_error_preview_load: {
    zh: "预览图已失效，请重新生成预览后再导出。",
    en: "The preview image is no longer available. Generate a new preview before exporting.",
  },
  recipe_export_model_surface_unavailable: {
    zh: "模型贴图暂不支持配方导出，因为配方无法包含上传模型和选面。",
    en: "Recipe export is unavailable for model texture because the uploaded model and selected face cannot be included yet.",
  },
  recipe_export_error_unknown: {
    zh: "导出没有完成，请稍后重试。",
    en: "The export did not finish. Please try again.",
  },
  recipe_import_title: {
    zh: "恢复项目",
    en: "Restore Project",
  },
  recipe_import_source_label: {
    zh: "来源",
    en: "Source",
  },
  recipe_import_source_png: {
    zh: "PNG 分享卡",
    en: "PNG Share Card",
  },
  recipe_import_source_json: {
    zh: "Lumina 项目文件",
    en: "Lumina Project File",
  },
  recipe_import_version_label: {
    zh: "应用版本",
    en: "App Version",
  },
  recipe_import_created_label: {
    zh: "创建时间",
    en: "Created",
  },
  recipe_import_lut_label: {
    zh: "LUT",
    en: "LUT",
  },
  recipe_import_color_mode_label: {
    zh: "色彩模式",
    en: "Color Mode",
  },
  recipe_import_size_label: {
    zh: "尺寸",
    en: "Size",
  },
  recipe_import_warnings_label: {
    zh: "警告",
    en: "Warnings",
  },
  recipe_import_confirm: {
    zh: "确认恢复",
    en: "Confirm Restore",
  },
  recipe_import_continue_workshop: {
    zh: "导入并继续编辑",
    en: "Import and Continue Editing",
  },
  recipe_import_cancel: {
    zh: "取消",
    en: "Cancel",
  },
  announcement_title: {
    zh: "版本更新",
    en: "What's New",
  },
  announcement_close: {
    zh: "关闭",
    en: "Close",
  },
  announcement_close_label: {
    zh: "稍后再看",
    en: "Later",
  },
  announcement_mark_read: {
    zh: "知道了",
    en: "Got it",
  },
  announcement_version_label: {
    zh: "发布日期",
    en: "Released",
  },
  recipe_import_success: {
    zh: "项目已恢复",
    en: "Project restored",
  },
  recipe_import_error: {
    zh: "导入失败：{error}",
    en: "Import failed: {error}",
  },
  recipe_import_error_unreadable: {
    zh: "无法读取这个分享卡文件，请确认文件未损坏且来自 Lumina。",
    en: "This share card could not be read. Make sure the file is not corrupted and was created by Lumina.",
  },
  recipe_import_not_share_card: {
    zh: "该 PNG 不包含 Lumina 配方数据",
    en: "This PNG does not contain Lumina recipe data",
  },
  recipe_export_with_sidecar: {
    zh: "同时导出 JSON",
    en: "Also export JSON",
  },
  recipe_custom_button: {
    zh: "自定义配方",
    en: "Custom Recipe",
  },
  recipe_custom_disabled_region: {
    zh: "请先在预览图上点选一个颜色区域，再打开自定义配方",
    en: "Click a color region in the preview first, then open Custom Recipe",
  },
  recipe_custom_undo: {
    zh: "撤销编辑",
    en: "Undo edit",
  },
  recipe_custom_applied_toast: {
    zh: "已应用到当前区域。可以继续调整，或换一个区域再打开。",
    en: "Applied to this region. Keep tweaking, or pick another region and reopen.",
  },
  recipe_custom_current_region: {
    zh: "当前区域",
    en: "Current region",
  },
  recipe_custom_region_multiple: {
    zh: "已选 {count} 个区域",
    en: "{count} regions selected",
  },
  recipe_custom_title: {
    zh: "自定义配方编辑器",
    en: "Custom Recipe Editor",
  },
  recipe_custom_close: {
    zh: "关闭",
    en: "Close",
  },
  recipe_custom_layer_count: {
    zh: "{count} 层",
    en: "{count} layers",
  },
  recipe_custom_layer_label: {
    zh: "第 {index} 层",
    en: "Layer {index}",
  },
  recipe_custom_add_layer: {
    zh: "添加层",
    en: "Add Layer",
  },
  recipe_custom_remove_layer: {
    zh: "删除层",
    en: "Remove Layer",
  },
  recipe_custom_drag_handle_label: {
    zh: "按住可以拖拽更换层序",
    en: "Hold and drag to reorder layers",
  },
  recipe_custom_predict: {
    zh: "预测颜色",
    en: "Predict Color",
  },
  recipe_custom_predicting: {
    zh: "正在预测…",
    en: "Predicting…",
  },
  recipe_custom_predict_hint: {
    zh: "点击「预测颜色」查看当前配方的预览颜色。",
    en: "Use Predict Color to preview the current recipe.",
  },
  recipe_custom_preview_color: {
    zh: "预览颜色",
    en: "Preview Color",
  },
  recipe_custom_rgb_label: {
    zh: "RGB",
    en: "RGB",
  },
  recipe_custom_lab_label: {
    zh: "Lab",
    en: "Lab",
  },
  recipe_custom_apply: {
    zh: "应用到选区",
    en: "Apply to Selection",
  },
  recipe_custom_applying: {
    zh: "正在应用…",
    en: "Applying…",
  },
  recipe_custom_region_required: {
    zh: "请先选中至少一个区域，再应用自定义配方。",
    en: "Select at least one region before applying a custom recipe.",
  },
  recipe_custom_region_count: {
    zh: "目标区域：{count}",
    en: "Target Regions: {count}",
  },
  recipe_custom_pattern_placeholder: {
    zh: "输入配方，可以快速应用，例如 WRYBG",
    en: "Enter a recipe to apply quickly, e.g. WRYBG",
  },
  recipe_custom_pattern_hint: {
    zh: "可输入颜色字母快速应用。",
    en: "Enter color letters to apply quickly.",
  },
  recipe_custom_pattern_apply: {
    zh: "快速应用",
    en: "Quick Apply",
  },
  recipe_custom_pattern_invalid: {
    zh: "无法识别的字符：{char}",
    en: "Unrecognized character: {char}",
  },
  recipe_custom_predict_failed: {
    zh: "颜色预测失败",
    en: "Color prediction failed",
  },
  recipe_custom_apply_failed: {
    zh: "应用自定义配方失败",
    en: "Failed to apply custom recipe",
  },
  recipe_custom_layer_upgrade_warning: {
    zh: "新配方 {new} 层比当前预览的 {old} 层多，应用后整张图都会按新层数重新出图。再点一次确认。",
    en: "The new recipe has {new} layers, more than the current {old}-layer preview. Applying will re-render the whole image at the new layer count. Click again to confirm.",
  },
  recipe_custom_layer_upgrade_confirm: {
    zh: "确认升级层数并应用",
    en: "Confirm layer upgrade",
  },
  recipe_custom_predict_no_forward_model: {
    zh: "当前 LUT 没带预测模型，无法算出配方的颜色。",
    en: "This LUT has no forward model, so the recipe color can't be predicted.",
  },
  recipe_custom_target_from_model: {
    zh: "来自模型",
    en: "From Model",
  },
  recipe_custom_history_title: {
    zh: "历史配方",
    en: "Recipe History",
  },
  recipe_custom_history_empty: {
    zh: "应用一次后，这里会留下用过的配方。目前还没有历史记录哦。",
    en: "After you apply a recipe, it will appear here. No history yet.",
  },
  recipe_custom_history_layers: {
    zh: "{count} 层",
    en: "{count} layers",
  },
  recipe_import_lut_missing: {
    zh: "LUT 未找到，请手动选择兼容的 LUT",
    en: "LUT not found, please select a compatible LUT manually",
  },
  recipe_import_predictive_lut_unavailable: {
    zh: "此项目使用当前暂不可用的反推 LUT。请改用经典 LUT 或耗材档案。",
    en: "This project uses an inferred LUT, which is currently unavailable. Use a classic LUT or material archive instead.",
  },
  recipe_import_lut_degraded: {
    zh: "原 LUT 记录未找到，已按名称与颜色模式匹配，请确认选中了预期 LUT。",
    en: "Original LUT record unavailable; matched by name and color mode. Confirm the intended LUT is selected.",
  },
  recipe_import_warning_secondary_lut_missing: {
    zh: "部分多选 LUT 在本机未找到，已从导入选择中移除。",
    en: "Some selected LUTs were not found locally and were removed from the imported selection.",
  },
  recipe_import_warning_fridge_conflict_puzzle: {
    zh: "导入的配方同时启用了冰箱贴模式和拼图模式。为保持状态有效，拼图模式已被禁用。",
    en: "The imported recipe enabled both fridge magnet mode and puzzle mode. Puzzle mode has been disabled to keep the state valid.",
  },
  recipe_import_warning_fridge_conflict_large_format: {
    zh: "导入的配方同时启用了冰箱贴模式和大画幅切片。为保持状态有效，大画幅模式已被禁用。",
    en: "The imported recipe enabled both fridge magnet mode and large-format tiling. Large-format mode has been disabled to keep the state valid.",
  },
  recipe_import_warning_fridge_conflict_loop: {
    zh: "导入的配方同时启用了冰箱贴模式和挂件环。为保持状态有效，挂件环已被禁用。",
    en: "The imported recipe enabled both fridge magnet mode and a keychain loop. The loop has been disabled to keep the state valid.",
  },
  recipe_import_warning_puzzle_conflict_large_format: {
    zh: "导入的配方同时启用了拼图模式和大画幅切片。为保持状态有效，大画幅模式已被禁用。",
    en: "The imported recipe enabled both puzzle mode and large-format tiling. Large-format mode has been disabled to keep the state valid.",
  },
  recipe_import_warning_puzzle_conflict_loop: {
    zh: "导入的配方同时启用了拼图模式和挂件环。为保持状态有效，挂件环已被禁用。",
    en: "The imported recipe enabled both puzzle mode and a keychain loop. The loop has been disabled to keep the state valid.",
  },
  recipe_import_warning_large_format_conflict_loop: {
    zh: "导入的配方开启了大画幅分块，已关闭挂件环。",
    en: "The keychain loop was turned off because the imported recipe uses large-format tiling.",
  },
  recipe_import_warning_back_labels_unavailable: {
    zh: "导入的配方启用了拼图背面标签。当前版本暂不支持背面标签，已自动关闭。",
    en: "The imported recipe enabled puzzle back labels. Back labels are not available in this version and have been disabled.",
  },
  recipe_import_warning_spatial_edits_not_serialized: {
    zh: "这个旧项目未保存局部改色的空间数据，无法还原缺失的选区；原图和其他参数仍会恢复。",
    en: "This older project did not save the spatial data for local color edits. Missing selections cannot be recovered; the original source and other settings will still be restored.",
  },
  recipe_import_warning_region_recipes_not_restored: {
    zh: "这个旧项目缺少区域配方的实际掩码，不能确定原来的应用范围；已保留配方历史，可重新选区后应用。",
    en: "This older project is missing the actual masks for region recipes, so their original scope cannot be recovered. Recipe history is kept for reuse after selecting a new region.",
  },
  recipe_import_workshop_degraded: {
    zh: "分享卡中的创意工坊编辑数据已损坏或当前不可用；主图和转换参数仍可正常导入。",
    en: "The workshop editing data in this share card is damaged or unavailable. The main image and converter settings can still be imported.",
  },
  workshop_project_snapshots_unsupported: {
    zh: "当前创意工坊模块版本不支持工程快照。请安装支持快照的版本。",
    en: "This Workshop module version does not support project snapshots. Install a version that supports snapshots.",
  },
  workshop_project_save_disconnected: {
    zh: "创意工坊模块连接已断开。请在创意工坊重新打开或重新加载模块，再保存工程。",
    en: "The Workshop module disconnected. Reopen or reload it in Creative Workshop, then try saving again.",
  },
  workshop_project_restore_disconnected: {
    zh: "创意工坊模块连接已断开。请在创意工坊重新打开或重新加载模块，再重试打开工程。",
    en: "The Workshop module disconnected. Reopen or reload it in Creative Workshop, then try opening the project again.",
  },
  recipe_import_schema_newer: {
    zh: "配方版本较新，部分参数可能无法恢复",
    en: "Recipe uses a newer schema version — some parameters may not restore",
  },
  recipe_import_asset_corrupt: {
    zh: "素材数据损坏，无法恢复原始文件",
    en: "Asset data is corrupted — unable to restore original file",
  },
  action_lut_match_label: {
    zh: "LUT 匹配",
    en: "LUT Match",
  },
  action_lut_match_legacy: {
    zh: "传统查表",
    en: "Legacy KD-tree",
  },
  action_lut_match_predictive: {
    zh: "预测式运行时",
    en: "Predictive Runtime",
  },
  action_lut_match_mode_key: {
    zh: "模式 {mode}",
    en: "Mode {mode}",
  },
  recipe_editor_button: {
    zh: "自定义配方",
    en: "Custom Recipe",
  },
  recipe_editor_title: {
    zh: "自定义配方编辑器",
    en: "Custom Recipe Editor",
  },
  recipe_editor_layers_label: {
    zh: "按层编辑当前选区的配方，并可直接预测颜色。",
    en: "Edit the per-layer recipe for the current selection and predict its color.",
  },
  recipe_editor_layer_n: {
    zh: "第 {n} 层",
    en: "Layer {n}",
  },
  recipe_editor_add_layer: {
    zh: "添加层",
    en: "Add Layer",
  },
  recipe_editor_remove_layer: {
    zh: "删除层",
    en: "Remove Layer",
  },
  recipe_editor_move_up: {
    zh: "上移",
    en: "Move Up",
  },
  recipe_editor_move_down: {
    zh: "下移",
    en: "Move Down",
  },
  recipe_editor_predict: {
    zh: "预测颜色",
    en: "Predict Color",
  },
  recipe_editor_predict_loading: {
    zh: "预测中...",
    en: "Predicting...",
  },
  recipe_editor_predict_failed: {
    zh: "颜色预测失败",
    en: "Color prediction failed",
  },
  recipe_editor_search: {
    zh: "搜索候选",
    en: "Search Recipes",
  },
  recipe_editor_search_loading: {
    zh: "搜索中...",
    en: "Searching...",
  },
  recipe_editor_search_placeholder: {
    zh: "按层搜索，如 W?BK*",
    en: "Search by layer pattern, e.g. W?BK*",
  },
  recipe_editor_search_results: {
    zh: "候选配方",
    en: "Candidate Recipes",
  },
  recipe_editor_search_failed: {
    zh: "配方搜索失败",
    en: "Recipe search failed",
  },
  recipe_editor_apply: {
    zh: "应用到选区",
    en: "Apply to Selection",
  },
  recipe_editor_apply_failed: {
    zh: "配方应用失败",
    en: "Failed to apply recipe override",
  },
  recipe_editor_clear: {
    zh: "清除覆盖",
    en: "Clear Override",
  },
  recipe_editor_no_region: {
    zh: "请先选择一个区域或选区。",
    en: "Select a region or active selection first.",
  },
  recipe_editor_upgrade_confirm: {
    zh: "当前全局层数为 {old}，应用该配方后会升到 {new} 层。继续吗？",
    en: "The current global layer count is {old}. Applying this recipe will upgrade it to {new}. Continue?",
  },
  cal_workflow_label: {
    zh: "工作流模式",
    en: "Workflow",
  },
  cal_generate_single_stage_btn: {
    zh: "生成 梯度色卡",
    en: "Generate Single-Stage Kit",
  },
  cal_download_kit: {
    zh: "下载 Kit ZIP",
    en: "Download Kit ZIP",
  },
  cal_download_manifest: {
    zh: "下载 Manifest",
    en: "Download Manifest",
  },
  cal_single_stage_jobs_title: {
    zh: "Single-Stage 任务",
    en: "Single-Stage Jobs",
  },
  cal_single_stage_jobs_desc: {
    zh: "每个颜色都会生成一个可打印的 3MF 任务",
    en: "One printable 3MF job is generated per color",
  },
  mat_gradient_generate_title: {
    zh: "生成梯度卡",
    en: "Generate Gradient Card",
  },
  mat_gradient_generate_desc: {
    zh: "生成用于打印和提取的梯度卡文件包（包含不同层高的切片配置文件和参数信息）。",
    en: "Generate gradient card print files (including slicer profiles and parameters) used for printing and color extraction.",
  },
  mat_gradient_generate_notice_desc: {
    zh: "打印前请务必阅读此说明，以确保后续操作顺利进行。",
    en: "Please read these instructions before printing to ensure smooth operation later.",
  },
  mat_gradient_extract_title: {
    zh: "提取梯度卡数据",
    en: "Extract Gradient Card Data",
  },
  mat_gradient_extract_desc: {
    zh: "首先导入下载好的梯度卡ZIP，然后分别上传白底与黑底照片，并框选出色块区域即可完成提取。",
    en: "First import the downloaded gradient card ZIP, then upload the white and black background photos separately, and bound the color blocks area to complete extraction.",
  },
  mat_gradient_invalid_zip_error: {
    zh: "你上传的 ZIP 不是正确的梯度卡 Kit ZIP，请重新选择生成时下载的 Kit ZIP。",
    en: "The uploaded ZIP is not a valid gradient card kit. Please reselect the Kit ZIP downloaded during generation.",
  },
  mat_gradient_extract_inputs_required_error: {
    zh: "请先选择 Kit ZIP，并上传白底图和黑底图。",
    en: "Please choose the Kit ZIP and upload both the white and black images first.",
  },
  mat_gradient_extract_corners_required_error: {
    zh: "请先在白底图和黑底图上各点选四个角。",
    en: "Please mark four corners on both the white and black images first.",
  },
  mat_gradient_extract_colorchecker_pair_required_error: {
    zh: "ColorChecker 校色图需要白底图和黑底图都确认后才能用于梯度卡拟合。",
    en: "Confirm both white and black ColorChecker images before using them for gradient-card fitting.",
  },
  mat_gradient_colorchecker_confirm_error: {
    zh: "ColorChecker 校色图确认失败，请重新执行校色后再试。",
    en: "Failed to confirm the ColorChecker calibrated image. Please recalibrate and try again.",
  },
  mat_gradient_invalid_image_error: {
    zh: "上传的图片无法识别，请重新选择清晰且完整的梯度卡照片。",
    en: "The uploaded image could not be read. Please reselect a clear and complete gradient card photo.",
  },
  mat_gradient_heic_unsupported_error: {
    zh: "当前环境暂不支持 HEIC/HEIF 图片，请先转换为 PNG 或 JPG 后再上传。",
    en: "HEIC/HEIF images are not supported in the current environment. Please convert them to PNG or JPG before uploading.",
  },
  mat_gradient_invalid_corner_error: {
    zh: "四角数据无效，请重新点选四个角后再试。",
    en: "The corner selection is invalid. Please re-mark the four corners and try again.",
  },
  mat_gradient_invalid_orientation_error: {
    zh: "无法可靠判断梯度卡方向，请检查图片方向和四角位置后重试。",
    en: "The gradient card orientation could not be determined reliably. Please check the image orientation and corner positions, then try again.",
  },
  mat_gradient_extract_failed_error: {
    zh: "梯度卡提取失败，请重试。",
    en: "Gradient card extraction failed. Please try again.",
  },
  mat_gradient_rotate_white_failed: {
    zh: "白底梯度卡图片旋转失败，请重试。",
    en: "Failed to rotate the white gradient card image. Please try again.",
  },
  mat_gradient_rotate_black_failed: {
    zh: "黑底梯度卡图片旋转失败，请重试。",
    en: "Failed to rotate the black gradient card image. Please try again.",
  },
  mat_gradient_save_requires_extract_error: {
    zh: "请先完成提取，再保存耗材档案。",
    en: "Please complete extraction before saving the material archive.",
  },
  mat_gradient_save_name_required_error: {
    zh: "请输入耗材名称后再保存。",
    en: "Please enter a material name before saving.",
  },
  mat_gradient_save_session_expired_error: {
    zh: "当前提取结果已失效，请重新提取后再保存。",
    en: "The current extraction result has expired. Please run extraction again before saving.",
  },
  mat_gradient_save_target_missing_error: {
    zh: "目标耗材档案不存在，可能已被删除，请刷新后重试。",
    en: "The target material archive no longer exists. It may have been deleted. Please refresh and try again.",
  },
  mat_gradient_save_target_invalid_error: {
    zh: "目标耗材档案已损坏，无法继续保存，请检查后重试。",
    en: "The target material archive is invalid, so saving cannot continue. Please check it and try again.",
  },
  mat_gradient_save_failed_error: {
    zh: "保存耗材档案失败，请重试。",
    en: "Saving the material archive failed. Please try again.",
  },
  mat_gradient_material_name_label: {
    zh: "耗材名称",
    en: "Material Name",
  },
  mat_gradient_material_name_placeholder: {
    zh: "输入要保存的耗材名称",
    en: "Enter the material name to save",
  },
  mat_gradient_brand_label: {
    zh: "品牌（可选）",
    en: "Brand (optional)",
  },
  mat_gradient_brand_placeholder: {
    zh: "例如：瑞贝思、拓竹",
    en: "e.g. Ribes, Bambu Lab",
  },
  mat_gradient_anchor_section_title: {
    zh: "色块位置（决定读取顺序）",
    en: "Pure Block Position (Drives Sampling Order)",
  },
  mat_gradient_anchor_option_tl: {
    zh: "左上角",
    en: "Top-left",
  },
  mat_gradient_anchor_option_tr: {
    zh: "右上角",
    en: "Top-right",
  },
  mat_gradient_anchor_option_br: {
    zh: "右下角",
    en: "Bottom-right",
  },
  mat_gradient_anchor_option_bl: {
    zh: "左下角",
    en: "Bottom-left",
  },
  mat_gradient_image_source_section_title: {
    zh: "图像来源",
    en: "Image Source",
  },
  mat_gradient_image_source_section_desc: {
    zh: "请确认上传的两张梯度卡图是「相机/扫描仪原图」还是「ColorChecker 校正/还原图」。色卡校正可减少相机色差，通常有利于拟合；请保持白底图、黑底图使用同一相机、曝光、白平衡和校色设置，并关注采样区域是否出现高光/阴影裁切。若出现「零厚度白底采样接近纯白」等警告，请按该警告处理。",
    en: "Tell the system whether the two uploaded gradient-card images are direct camera/scanner captures (raw) or ColorChecker-corrected/restored renders. ColorChecker correction can reduce camera color bias and can help the fit; keep the white/black images on the same camera, exposure, white balance, and calibration settings, and watch for highlight/shadow clipping in the sampled area. If warnings such as \"zero-thickness white near pure white\" appear, treat those warnings as the deciding signal.",
  },
  mat_gradient_image_source_option_raw: {
    zh: "原图（相机/扫描仪直出，推荐）",
    en: "Raw photo (camera/scanner direct, recommended)",
  },
  mat_gradient_image_source_option_restored: {
    zh: "ColorChecker 校正/还原图",
    en: "ColorChecker-corrected / restored image",
  },
  mat_gradient_image_source_restored_warning: {
    zh: "已选择「ColorChecker 校正/还原图」。该来源会与原图记录分开合并；请确认两张图使用同一校色设置，且 Stage A 采样区域没有裁切。若出现「零厚度白底采样接近纯白」等警告，请重新拍摄或调整曝光/校色设置后再提取。",
    en: "ColorChecker-corrected/restored source selected. This source is kept separate from raw captures during merging; make sure both images use the same calibration settings and the sampled Stage A area is not clipped. If warnings such as \"zero-thickness white near pure white\" appear, re-capture or adjust exposure/calibration before extracting again.",
  },
  mat_gradient_image_source_mismatch_error: {
    zh: "本次上传的图像来源与该耗材已有的验证记录不一致，无法合并。请使用相同来源（同为原图或同为校正/还原图）重新拍摄，或在保存时改用「覆盖」模式以丢弃原有验证记录。",
    en: "The image source of this capture does not match the existing verification runs for this material, so they cannot be merged. Re-capture using the same source (raw or corrected/restored) or use override mode when saving to discard previous verification runs.",
  },
  mat_gradient_aggregation_method_refit_combined_samples: {
    zh: "合并样本重拟合",
    en: "Refit on combined samples",
  },
  "mat_gradient_aggregation_strategy_bias_filter_v1+cross_val": {
    zh: "偏置过滤 + 交叉验证",
    en: "Bias filter + cross-val",
  },
  mat_gradient_bias_flag_c0_white_avg_gt_0_95: {
    zh: "白底零厚度像素接近纯白（C0_white > 0.95，可能裁切/过亮归一化）",
    en: "Zero-thickness white near pure white (C0_white > 0.95, possible clipping or overbright normalization)",
  },
  mat_gradient_bias_flag_image_source_restored: {
    zh: "图像来源标记为「ColorChecker 校正/还原图」",
    en: "Image source tagged as ColorChecker-corrected/restored",
  },
  mat_gradient_bias_flag_white_substrate_flat: {
    zh: "白底信号过弱（朝向不可分辨）",
    en: "White substrate signal too flat",
  },
  mat_gradient_bias_flag_black_substrate_flat: {
    zh: "黑底信号过弱（朝向不可分辨）",
    en: "Black substrate signal too flat",
  },
  mat_gradient_bias_flag_orientation_unreliable: {
    zh: "朝向打分不可靠（提示性，不参与硬过滤）",
    en: "Orientation ranking unreliable (advisory, not used for hard filter)",
  },
  mat_gradient_bias_flag_c0_white_avg_lt_0_60: {
    zh: "白底零厚度像素过暗（C0_white < 0.60，曝光不足或角点选错）",
    en: "Zero-thickness white too dark (C0_white < 0.60, underexposed or wrong anchor)",
  },
  mat_gradient_bias_flag_mean_de_gt_3: {
    zh: "本次拟合平均 ΔE > 3（拟合本身已不可信，禁止其样本进入联合重拟）",
    en: "Run's own mean ΔE > 3 (fit already unreliable; samples blocked from joint refit)",
  },
  mat_gradient_bias_flag_c0_session_outlier: {
    zh: "白底读数与同期校准的其他材料中位数偏差过大（疑似白底取样位置错误或光照不一致，建议重拍）",
    en: "White-substrate reading deviates from the session median across other materials (likely wrong patch sample or inconsistent lighting; please re-shoot)",
  },
  mat_gradient_aggregation_excluded_reason_cross_val: {
    zh: "交叉验证排序",
    en: "Cross-val ranking",
  },
  mat_gradient_aggregation_excluded_reason_c0_white_pairwise_mismatch: {
    zh: "白底亮度与新捕获相差过大（>1.5×，光照环境不一致）",
    en: "White-substrate brightness differs from fresh capture by more than 1.5x (inconsistent lighting)",
  },
  mat_gradient_aggregation_excluded_reason_c0_session_outlier: {
    zh: "白底跨材料一致性（与同 session 其他材料的中位数偏差超阈值）",
    en: "Cross-material session white_C0 outlier (deviates from same-session median beyond threshold)",
  },
  mat_gradient_saved_material_title: {
    zh: "底层参数文件（可选导出）",
    en: "Low-Level Parameter Files (Optional Export)",
  },
  mat_gradient_saved_material_desc: {
    zh: "提取结果已自动保存至软件本地，普通用户无需下载。这些底层文件仅供跨设备备份或高级调试使用。",
    en: "Extraction results are automatically saved locally; normal users do not need to download them. These low-level files are only for cross-device backup or advanced debugging.",
  },
  mat_gradient_download_material_btn: {
    zh: "导出基础耗材信息 (material.json)",
    en: "Export Basic Material Info (material.json)",
  },
  mat_gradient_library_title: {
    zh: "耗材库",
    en: "Material Library",
  },
  mat_gradient_library_desc: {
    zh: "浏览已保存的 Stage A 耗材档案，并支持多选导出 ZIP 或批量导入 ZIP。",
    en: "Browse saved Stage A material archives, export selected ZIP bundles, or import ZIP bundles in bulk.",
  },
  lut_library_title: {
    zh: "LUT库",
    en: "LUT Library",
  },
  lut_library_total_label: {
    zh: "本地 LUT",
    en: "Local LUTs",
  },
  lut_library_cloud_label: {
    zh: "云端安装",
    en: "Cloud Installed",
  },
  lut_library_custom_label: {
    zh: "自定义",
    en: "Custom",
  },
  lut_library_mode_count_label: {
    zh: "颜色模式",
    en: "Color Modes",
  },
  lut_library_refresh_btn: {
    zh: "刷新本地库",
    en: "Refresh Library",
  },
  lut_library_empty: {
    zh: "没有匹配的本地 LUT。",
    en: "No matching local LUTs.",
  },
  lut_library_load_failed: {
    zh: "读取本地 LUT 库失败",
    en: "Failed to load local LUT library",
  },
  lut_library_origin_cloud: {
    zh: "云端",
    en: "Cloud",
  },
  lut_library_origin_custom: {
    zh: "自定义",
    en: "Custom",
  },
  lut_library_origin_preset: {
    zh: "预设",
    en: "Preset",
  },
  lut_library_color_mode_label: {
    zh: "颜色模式",
    en: "Color Mode",
  },
  lut_library_source_kind_label: {
    zh: "来源类型",
    en: "Source Kind",
  },
  lut_library_unknown: {
    zh: "未知",
    en: "Unknown",
  },
  lut_sync_title: {
    zh: "云端 LUT 库",
    en: "Cloud LUT Library",
  },
  lut_sync_catalog_count_label: {
    zh: "云端条目",
    en: "Cloud Items",
  },
  lut_sync_catalog_loaded_inline: {
    zh: "已加载 {loaded} / {total} 个云端 LUT",
    en: "Loaded {loaded} / {total} cloud LUTs",
  },
  lut_sync_installed_count_label: {
    zh: "已安装",
    en: "Installed",
  },
  lut_sync_config_label: {
    zh: "远端配置",
    en: "Remote",
  },
  lut_sync_configured: {
    zh: "已配置",
    en: "Configured",
  },
  lut_sync_not_configured: {
    zh: "未配置",
    en: "Not configured",
  },
  lut_sync_installed_btn: {
    zh: "已安装",
    en: "Installed",
  },
  lut_sync_local_available_btn: {
    zh: "已安装",
    en: "Installed",
  },
  lut_sync_install_success: {
    zh: "LUT 已下载并安装到本地。",
    en: "LUT downloaded and installed locally.",
  },
  lut_sync_catalog_empty: {
    zh: "没有匹配的云端 LUT。",
    en: "No matching cloud LUTs.",
  },
  lut_sync_loading: {
    zh: "正在加载云端 LUT...",
    en: "Loading cloud LUTs...",
  },
  lut_sync_content_fingerprint_label: {
    zh: "内容指纹",
    en: "Fingerprint",
  },
  lut_sync_color_mode_label: {
    zh: "颜色模式",
    en: "Color Mode",
  },
  lut_sync_catalog_state_not_installed: {
    zh: "未下载",
    en: "Not Downloaded",
  },
  lut_sync_catalog_state_installed: {
    zh: "已安装",
    en: "Installed",
  },
  lut_sync_catalog_state_local_available: {
    zh: "已安装",
    en: "Installed",
  },
  mat_sync_busy_error: {
    zh: "耗材库正在入库，请稍候重试。",
    en: "The material library is busy; please retry shortly.",
  },
  mat_sync_proxy_error: {
    zh: "无法通过系统代理连接云端耗材库。请检查代理设置；如果从源码运行并使用 SOCKS 代理，请安装 httpx[socks] 后重试。",
    en: "The system proxy could not connect to the cloud material library. Check your proxy settings. If you run from source with a SOCKS proxy, install httpx[socks] and try again.",
  },
  lut_sync_proxy_error: {
    zh: "无法通过系统代理连接云端 LUT 库。请检查代理设置；如果从源码运行并使用 SOCKS 代理，请安装 httpx[socks] 后重试。",
    en: "The system proxy could not connect to the cloud LUT library. Check your proxy settings. If you run from source with a SOCKS proxy, install httpx[socks] and try again.",
  },
  mat_sync_network_error: {
    zh: "耗材下载连接失败，请检查网络后重试。",
    en: "Material download failed; check your network and retry.",
  },
  mat_sync_timeout_error: {
    zh: "耗材下载连接超时，请检查网络后重试。",
    en: "Material download timed out; check your network and retry.",
  },
  mat_sync_package_error: {
    zh: "耗材包完整性校验失败，请重新下载。",
    en: "Material package validation failed; download it again.",
  },
  mat_sync_history_hint: { zh: "按本地安装时间查看版本，选择要恢复的版本。", en: "Versions are listed by local installation date. Select a version to restore." },
  mat_sync_history_unknown_date: { zh: "日期未知", en: "Date unknown" },
  mat_sync_history_current: { zh: "本地当前版本", en: "Current local version" },
  mat_sync_history_previous: { zh: "历史版本", en: "Previous version" },
  mat_sync_history_empty: { zh: "暂无可恢复的本地历史版本", en: "No local history available to restore" },
  mat_sync_history_close: { zh: "关闭", en: "Close" },
  mat_sync_history_restore: { zh: "恢复所选版本", en: "Restore selected version" },
  mat_sync_local_section_title: {
    zh: "本地历史版本",
    en: "Local Version History",
  },
  mat_gradient_library_select_item_label: {
    zh: "选择耗材「{materialName}」",
    en: 'Select material "{materialName}"',
  },
  mat_gradient_library_loading: {
    zh: "正在加载耗材库...",
    en: "Loading material library...",
  },
  mat_gradient_library_empty: {
    zh: "还没有已保存的耗材档案。先查找现成档案，或用梯度卡自行建档。",
    en: "No saved material profiles yet. Find existing profiles or create your own with gradient cards.",
  },
  mat_gradient_library_verification_count_label: {
    zh: "验证次数",
    en: "Verification Runs",
  },
  mat_gradient_library_directory_label: {
    zh: "目录名",
    en: "Directory",
  },
  mat_gradient_library_brand_label: {
    zh: "品牌",
    en: "Brand",
  },
  mat_gradient_library_brand_unassigned: {
    zh: "未分组",
    en: "Unassigned",
  },
  basic_material_picker_brand_unassigned: {
    zh: "未分组",
    en: "Unassigned",
  },
  mat_gradient_library_card_official: {
    zh: "官方",
    en: "Official",
  },
  mat_gradient_library_card_used_count: {
    zh: "已用 {count} 次",
    en: "Used {count}×",
  },
  mat_gradient_library_layer_height_label: {
    zh: "采集层高",
    en: "Calibration Layer Height",
  },
  mat_gradient_library_calibration: { zh: "标定信息", en: "Calibration" },
  mat_gradient_library_files: { zh: "文件信息", en: "File information" },
  mat_gradient_library_browse_summary: { zh: "耗材库 · {count} 个耗材", en: "Material library · {count} materials" },
  mat_gradient_library_collapse_all: { zh: "全部收起", en: "Collapse all" },
  mat_gradient_library_expand_all: { zh: "全部展开", en: "Expand all" },
  library_pin_hint: { zh: "每次进入仓库时自动展开", en: "Expand automatically whenever you open the library" },
  mat_gradient_library_reorder_hint: { zh: "拖拽调整品牌顺序，也可用上下方向键调整", en: "Drag to reorder brands, or use the up and down arrow keys" },
  mat_gradient_library_brand_count: { zh: "{count}种", en: "{count} types" },
  mat_gradient_library_pin_brand: { zh: "固定展开 {brand}", en: "Pin {brand} open" },
  mat_gradient_library_unpin_brand: { zh: "取消固定 {brand}", en: "Unpin {brand}" },
  mat_gradient_library_pin_hint: { zh: "每次进入耗材库时自动展开", en: "Expand automatically whenever you open the library" },
  mat_gradient_library_unpin_hint: { zh: "取消默认展开", en: "Stop expanding by default" },
  mat_gradient_library_cloud_upload_btn: {
    zh: "上传到云端",
    en: "Upload to Cloud",
  },
  mat_gradient_library_cloud_upload_password_prompt: {
    zh: "请输入官方审批密码，用于上传这个耗材到云端待审核队列。",
    en: "Enter the official approval password to upload this material to the cloud review queue.",
  },
  mat_gradient_library_cloud_upload_success: {
    zh: "耗材已提交到云端待审核队列。",
    en: "Material uploaded to the cloud review queue.",
  },
  mat_gradient_library_cloud_upload_failed: {
    zh: "上传到云端失败",
    en: "Failed to upload material to cloud",
  },
  mat_gradient_library_duplicate_badge: {
    zh: "同名 {count} 份",
    en: "{count} copies",
  },
  mat_gradient_library_card_meta: {
    zh: "目录：{directoryName} · 创建：{createdAt} · 最近更新：{updatedAt}",
    en: "Directory: {directoryName} · Created: {createdAt} · Last updated: {updatedAt}",
  },
  mat_gradient_library_import_failed: {
    zh: "导入耗材失败",
    en: "Failed to import materials",
  },
  mat_gradient_library_hide_history_btn: {
    zh: "收起验证历史",
    en: "Hide Verification History",
  },
  mat_gradient_library_history_close_btn: {
    zh: "关闭",
    en: "Close",
  },
  mat_gradient_material_saved_success: {
    zh: "耗材保存成功",
    en: "Material saved successfully",
  },
  mat_gradient_verification_saved_success: {
    zh: "耗材校验保存成功（已聚合 {count} 次校验结果）",
    en: "Verification saved successfully ({count} runs aggregated)",
  },
  ext_workflow_label: {
    zh: "工作流模式",
    en: "Workflow",
  },
  ext_single_stage_upload_title: {
    zh: "Single-Stage 数据集上传",
    en: "Single-Stage Dataset Upload",
  },
  ext_single_stage_upload_desc: {
    zh: "上传按 {substrate}/{color}/ 结构打包的 ZIP 数据集",
    en: "Upload a ZIP dataset organized as {substrate}/{color}/",
  },
  ext_single_stage_zip_label: {
    zh: "数据集 ZIP",
    en: "Dataset ZIP",
  },
  ext_single_stage_extract_btn: {
    zh: "提取 1_single_stage.json",
    en: "Extract 1_single_stage.json",
  },
  ext_single_stage_download_json: {
    zh: "下载 1_single_stage.json",
    en: "Download 1_single_stage.json",
  },
  ext_single_stage_fit_btn: {
    zh: "继续拟合 Stage A",
    en: "Fit Stage A",
  },
  ext_single_stage_summary_title: {
    zh: "数据集摘要",
    en: "Dataset Summary",
  },
  cal_workflow_legacy: {
    zh: "经典 LUT",
    en: "Classic LUT",
  },
  cal_workflow_single_stage: {
    zh: "梯度卡",
    en: "Gradient Card",
  },
  ext_workflow_legacy: {
    zh: "经典 LUT",
    en: "Classic LUT",
  },
  ext_workflow_single_stage: {
    zh: "梯度卡",
    en: "Gradient Card",
  },
  material_recipe_layer_label: {
    zh: "第 {index} 层",
    en: "Layer {index}",
  },
  tutorial_launcher_label: {
    zh: "新手引导",
    en: "Beginner tour",
  },
  tutorial_launcher_tooltip: {
    zh: "重新查看新手引导",
    en: "Replay the beginner tour",
  },
  tutorial_skip: {
    zh: "跳过引导",
    en: "Skip tour",
  },
  basic_material_cache_status_line_checking: {
    zh: "正在检查缓存…",
    en: "Checking caches…",
  },
  basic_material_cache_status_line_dynamic_ready: {
    zh: "动态层数缓存已就绪",
    en: "Dynamic layer cache ready",
  },
  basic_material_cache_status_line_dynamic_partial: {
    zh: "部分已缓存：首次转换需重新合并（约数秒）",
    en: "Partly cached: the first conversion re-merges candidates (a few seconds)",
  },
  basic_material_cache_status_line_dynamic_missing: {
    zh: "未预构建：首次转换会多花约 10–30 秒",
    en: "Not prepared: the first conversion takes about 10–30 s longer",
  },
  basic_material_cache_status_line_fixed_exhaustive: {
    zh: "使用已保存的穷举缓存",
    en: "Using the saved exhaustive cache",
  },
  basic_material_cache_status_line_fixed_smart: {
    zh: "使用已保存的智能缓存（{budget} 个候选）",
    en: "Using a saved smart cache ({budget} candidates)",
  },
  basic_material_cache_status_line_fixed_missing: {
    zh: "无已保存缓存：转换时临时采样 1M 个候选",
    en: "No saved cache: conversion samples 1M candidates on the fly",
  },
  basic_material_cache_status_line_error: {
    zh: "无法读取缓存状态",
    en: "Cache status unavailable",
  },
  basic_material_cache_manage_button: {
    zh: "管理缓存",
    en: "Manage caches",
  },
  basic_material_gamut_button: {
    zh: "查看色域",
    en: "View gamut",
  },
  workshop_source_banner_title: {
    zh: "创意工坊图像",
    en: "Creative Workshop image",
  },
  workshop_source_banner_module: {
    zh: "来源模块",
    en: "Source module",
  },
  workshop_source_banner_module_value: {
    zh: "{id} · v{version}",
    en: "{id} · v{version}",
  },
  workshop_source_banner_print_library: {
    zh: "当前打印色库",
    en: "Current print library",
  },
  workshop_source_banner_library_unavailable: {
    zh: "尚未选择可用色库",
    en: "No usable library selected",
  },
  workshop_source_banner_library_changed: {
    zh: "打印色库已变化；图纸原色不受影响，将按当前色库重新叠色。",
    en: "The print library changed. Source colors are unchanged and will be remapped with the current library.",
  },
  workshop_source_banner_guidance: {
    zh: "源色色块由创意工坊保留；下方 LUT 或耗材档案只负责叠色打印，不会覆盖源色。",
    en: "Source color blocks stay with the Workshop project. The LUT or material archive below controls layered printing without replacing those source colors.",
  },
  extractor_raw_preview_failed: {
    zh: "RAW 图片预览失败：{error}。请先转换为 PNG/JPG 后再试。",
    en: "RAW image preview failed: {error}. Please convert it to PNG or JPG and try again.",
  },
  lut_details_error_load_catalog: {
    zh: "LUT 详情目录加载失败",
    en: "Failed to load LUT details catalog",
  },
  lut_details_error_load_detail: {
    zh: "LUT 详情加载失败",
    en: "Failed to load LUT details",
  },
  five_color_error_select_lut_first: {
    zh: "请先选择 LUT",
    en: "Select a LUT first",
  },
  five_color_error_load_base_colors_failed: {
    zh: "基础色板加载失败",
    en: "Base palette loading failed",
  },
  five_color_error_match_failed: {
    zh: "按色值查询失败",
    en: "Color value lookup failed",
  },
  five_color_error_invalid_hex: {
    zh: "请输入 #RRGGBB 格式的色值",
    en: "Enter a color value in #RRGGBB format",
  },
  five_color_error_query_failed: {
    zh: "五色配方查询失败",
    en: "Five-color recipe lookup failed",
  },
  five_color_error_generate_swatch_failed: {
    zh: "色卡生成失败",
    en: "Swatch generation failed",
  },
  tutorial_step_upload_title: {
    zh: "导入图片或 SVG",
    en: "Import a picture or SVG",
  },
  tutorial_step_upload_body: {
    zh: "点击这里选择图片，或者直接把文件拖进来。支持 JPG、PNG 等常见图片，也可以导入 SVG 矢量图。\n上传后还可以裁剪、旋转图片。",
    en: "Click here to choose a picture, or drag a file in. Common formats such as JPG and PNG work, and you can also import SVG vector images.\nAfter uploading you can crop and rotate the picture.",
  },
  tutorial_step_source_title: {
    zh: "颜色设置：选「耗材档案」",
    en: "Color settings: choose Material Archive",
  },
  tutorial_step_source_body: {
    zh: "推荐选「耗材档案」：每种耗材单独建档，之后自由搭配，可以使用不同品牌的兼容耗材。先找现成档案，没有同款再打印梯度卡。已有经典 LUT 也可以继续使用。",
    en: "Material profiles are recommended: profile each filament separately, then freely combine compatible filaments from different brands. Look for existing profiles first; print gradient cards when there is no match. You can also continue using your Classic LUTs.",
  },
  tutorial_step_device_title: {
    zh: "先选好打印机和打印板",
    en: "First, choose your printer and build plate",
  },
  tutorial_step_device_body: {
    zh: "点「更改设备」选择切片软件（如 Orca Slicer、Bambu Studio）、打印机型号和喷嘴，再在下面选好打印板。\n只需设置一次，之后会自动记住；以后在「图像转换」页点「打印机热床」旁的「更改」也能回到这里。",
    en: "Click Change Device to choose your slicer (such as Orca Slicer or Bambu Studio), printer model and nozzle, then pick the build plate below.\nYou only need to do this once; it is remembered. Later, Change next to Printer Bed on the Converter page brings you back here.",
  },
  tutorial_step_materials_title: {
    zh: "选耗材：点开选择框",
    en: "Choose materials: open the picker",
  },
  tutorial_step_materials_body: {
    zh: "点「选择耗材…」打开耗材选择框。",
    en: "Click Choose materials… to open the material picker.",
  },
  tutorial_step_picker_palette_title: {
    zh: "推荐配色，找到你手上的耗材",
    en: "Recommended colors: find your filaments",
  },
  tutorial_step_picker_palette_body: {
    zh: "按下面的推荐准备耗材，再在搜索框输入品牌或颜色（比如「拓竹 白」）找到你手上的那卷，也可以在左侧按品牌筛选。透明耗材不在这里选，后面在「透明镀层」里打开。",
    en: "Use the recommendations below, then type a brand or color in the search box (such as \"Bambu white\") to find the filament you have, or filter by brand on the left. Clear filament is not picked here; you turn it on later under Transparent Coating.",
  },
  tutorial_palette_eight_title: {
    zh: "8 色：效果最好",
    en: "8 colors: best results",
  },
  tutorial_palette_clear_title: {
    zh: "7+1：7 色 + 透明首层",
    en: "7+1: 7 colors + a clear first layer",
  },
  tutorial_palette_clear_note: {
    zh: "0.08 mm 的首层很薄，热床稍有不平就容易打不好。很多用户（尤其是拓竹打印机）会用一卷透明耗材打首层，把误差填平。",
    en: "A 0.08 mm first layer is very thin, so a slightly uneven bed easily ruins it. Many people (especially with Bambu Lab printers) print the first layer in clear filament to even out the bed.",
  },
  tutorial_palette_four_title: {
    zh: "4 色",
    en: "4 colors",
  },
  tutorial_palette_four_note: {
    zh: "需要把 0.08 mm 首层调好；调不好的话，可以加一台 AMS 扩到 8 个槽位，改用 7+1。",
    en: "Needs a well-tuned 0.08 mm first layer. If you cannot get it reliable, add another AMS for 8 slots and use 7+1.",
  },
  tutorial_color_white: {
    zh: "白",
    en: "White",
  },
  tutorial_color_yellow: {
    zh: "黄",
    en: "Yellow",
  },
  tutorial_color_red: {
    zh: "红",
    en: "Red",
  },
  tutorial_color_blue: {
    zh: "蓝",
    en: "Blue",
  },
  tutorial_color_black: {
    zh: "黑",
    en: "Black",
  },
  tutorial_color_magenta: {
    zh: "品红",
    en: "Magenta",
  },
  tutorial_color_cyan: {
    zh: "青",
    en: "Cyan",
  },
  tutorial_color_green: {
    zh: "绿",
    en: "Green",
  },
  tutorial_color_clear: {
    zh: "透明",
    en: "Clear",
  },
  tutorial_step_coating_title: {
    zh: "透明首层：打开「透明镀层」",
    en: "Clear first layer: turn on Transparent Coating",
  },
  tutorial_step_coating_body: {
    zh: "用 7+1 方案时，在这里勾选「启用透明镀层」。画面朝下打印时，这层透明耗材就是贴着热床的首层，可以填平热床的误差。在切片软件里确认它用的是透明耗材。\n不用透明首层的话，保持关闭即可。",
    en: "If you use 7+1, tick Enable Transparent Coating here. When the picture is printed face down, this clear layer is the first layer on the bed and evens out bed unevenness. In your slicer, check that it uses the clear filament.\nIf you do not use a clear first layer, leave it off.",
  },
  tutorial_size_small: {
    zh: "小尺寸",
    en: "Small",
  },
  tutorial_size_large: {
    zh: "大尺寸",
    en: "Large",
  },
  tutorial_size_caption: {
    zh: "同一张图，打得越大，细节越清楚",
    en: "The same picture: printed larger, the details are clearer",
  },
  tutorial_step_picker_cards_title: {
    zh: "勾选耗材并收藏",
    en: "Select materials and favorite them",
  },
  tutorial_step_picker_cards_body: {
    zh: "点卡片选中耗材，可以多选。选中的耗材会按顺序显示在列表上方，点 × 可以移除。同一款耗材有多份档案时，优先选 ΔE 低、验证次数多的那份。\n点卡片上的星标，把常用耗材收藏起来。",
    en: "Click a card to select a material; you can select several. Selected materials are listed in order above the list, and × removes one. When one material has several profiles, prefer the one with a lower ΔE and more verifications.\nClick the star on a card to favorite the materials you use often.",
  },
  tutorial_step_picker_favorites_title: {
    zh: "下次在「收藏」里找",
    en: "Find them under Favorites next time",
  },
  tutorial_step_picker_favorites_body: {
    zh: "收藏过的耗材都在「收藏」页，下次打开不用再搜索。PLA、PETG 等标签页可以按材料类型筛选。",
    en: "Everything you favorite appears on the Favorites tab, so next time you do not need to search. The PLA, PETG and other tabs filter by material type.",
  },
  tutorial_step_picker_done_title: {
    zh: "确认数量，点「完成」",
    en: "Check the count and click Done",
  },
  tutorial_step_picker_done_body: {
    zh: "底部会显示已选耗材的数量，确认无误后点「完成」。",
    en: "The bottom bar shows how many materials are selected. When it looks right, click Done.",
  },
  tutorial_step_materials_summary_title: {
    zh: "已选耗材显示在这里",
    en: "Your selected materials appear here",
  },
  tutorial_step_materials_summary_body: {
    zh: "选好的耗材会带色块显示在这里，一眼就能核对颜色。需要调整时再点一下，重新打开选择框。",
    en: "Your selected materials are listed here with color swatches, so you can check them at a glance. Click again to reopen the picker and make changes.",
  },
  tutorial_step_backing_title: {
    zh: "底板耗材选白色",
    en: "Use white as the base plate material",
  },
  tutorial_step_backing_body: {
    zh: "「底板耗材」垫在画面最底下，相当于整幅图的背景色。通常选白色，颜色还原最好。",
    en: "The Base Plate Material sits underneath the whole picture and acts as its background color. White usually gives the most accurate colors.",
  },
  tutorial_step_materials_missing_title: {
    zh: "找不到同款耗材？",
    en: "Can't find your filament?",
  },
  tutorial_step_materials_missing_body: {
    zh: "在选择器里打开云端目录，核对品牌、系列、色号和层高，再下载需要的档案。打包版还可以从离线包挑选。没有同款时，生成并打印黑白梯度卡，上传照片提取，再加入当前配色。",
    en: "Open the cloud catalog in the picker. Check the brand, series, color code and layer height, then download the profiles you need. Packaged editions also offer an offline pack. If there is no match, print black and white gradient cards, extract their photos and add the profile to your palette.",
  },
  tutorial_step_layer_height_title: {
    zh: "层高与耗材档案保持一致",
    en: "Match the profile's layer height",
  },
  tutorial_step_layer_height_body: {
    zh: "查看所选档案的校准层高，并在这里和切片软件里使用相同层高。改用其他层高时，先找对应档案；没有时，再按目标层高打印梯度卡校准。",
    en: "Check the selected profiles' calibration layer height and use it here and in your slicer. For a different layer height, look for matching profiles first; if none exist, print and calibrate gradient cards at that height.",
  },
  tutorial_step_layer_count_title: {
    zh: "叠色层数：7–8 层就够",
    en: "Color layers: 7–8 is plenty",
  },
  tutorial_step_layer_count_body: {
    zh: "每个颜色由几层耗材叠成。理论上层数越多，能叠出的颜色和过渡越丰富，但打印时间也越长。通常 7–8 层就足够了。",
    en: "Each color is built from a stack of material layers. More layers can produce more colors and smoother transitions, but take longer to print. 7–8 layers is usually enough.",
  },
  tutorial_step_size_title: {
    zh: "设置尺寸",
    en: "Set the size",
  },
  tutorial_step_size_body: {
    zh: "在这里设置宽度和高度（毫米），需要在打印机的打印范围内。\n叠色画由一格格色块拼成：同一张图打得越大，每处细节分到的色块越多，画面越清晰。空间允许就尽量打大一些。底板厚度第一次保持默认即可。",
    en: "Set the width and height (mm) here, within your printer's build area.\nA color-stacked picture is made of small printed cells: the larger you print the same picture, the more cells each detail gets and the clearer it looks. Print as large as you can. Leave the base thickness at its default for your first print.",
  },
  tutorial_step_preview_title: {
    zh: "预览效果",
    en: "Preview",
  },
  tutorial_step_preview_body: {
    zh: "放好图片、选好颜色来源后，点击「预览」。转换结果会显示在屏幕中间的 3D 预览区，用来检查颜色和细节。\n不满意可以回去调整设置，再预览一次。",
    en: "Once the picture and color source are set, click Preview. The result appears in the 3D preview in the middle of the screen, so you can check colors and details.\nIf something looks off, adjust the settings and preview again.",
  },
  tutorial_step_view3d_title: {
    zh: "3D 预览：用鼠标查看",
    en: "3D preview: mouse controls",
  },
  tutorial_step_view3d_body: {
    zh: "中间这块区域是 3D 预览，预览后模型会显示在打印热床上。用下面的鼠标操作从各个角度检查效果，现在就可以在高亮区域里试一试。",
    en: "This middle area is the 3D preview. After you preview, the model appears on the print bed. Use these mouse controls to inspect it from any angle, and feel free to try them in the highlighted area now.",
  },
  tutorial_control_left_drag: {
    zh: "左键拖动",
    en: "Left-drag",
  },
  tutorial_control_rotate: {
    zh: "旋转视角",
    en: "Rotate the view",
  },
  tutorial_control_right_drag: {
    zh: "右键（或中键）拖动",
    en: "Right- or middle-drag",
  },
  tutorial_control_pan: {
    zh: "平移视图",
    en: "Pan the view",
  },
  tutorial_control_wheel: {
    zh: "滚动鼠标滚轮",
    en: "Scroll the wheel",
  },
  tutorial_control_zoom: {
    zh: "放大 / 缩小",
    en: "Zoom in / out",
  },
  tutorial_control_space_drag: {
    zh: "按住空格 + 左键拖动",
    en: "Hold Space + left-drag",
  },
  tutorial_control_space_pan: {
    zh: "也可以平移，适合触控板",
    en: "Also pans, handy on a trackpad",
  },
  tutorial_step_output_title: {
    zh: "生成并在切片软件中打开",
    en: "Generate and open in your slicer",
  },
  tutorial_step_output_body: {
    zh: "预览满意后，点击「生成并在 … 中打开」，模型会直接在切片软件（如 Orca Slicer）里打开；网页版或没有检测到切片软件时，点击「生成并下载 3MF」，再手动用切片软件打开。\n在切片软件里确认每个耗材槽位对应的颜色正确，就可以开始打印了。",
    en: "When the preview looks right, click Generate & open in … to open the model straight in your slicer (such as Orca Slicer). In the web version, or if no slicer is detected, click Generate & Download 3MF and open the file in your slicer yourself.\nIn the slicer, check that each filament slot has the right color, then print.",
  },
  tutorial_step_help_title: {
    zh: "遇到问题时",
    en: "When you need help",
  },
  tutorial_step_help_body: {
    zh: "设置项旁边的问号图标可以查看说明和在线文档；右上角这个菜单里的“反馈问题”可以把问题发给开发者。\n想再看一遍这份引导，随时打开这个菜单选择“新手引导”。祝打印顺利！",
    en: "The question-mark icons next to settings show explanations and link to the online docs, and Report a bug in this menu at the top right sends problems to the developers.\nTo see this tour again, open this menu and choose Beginner tour any time. Happy printing!",
  },
  tutorial_final_esc_tip: {
    zh: "小贴士：以后重装、换电脑或清空缓存再次弹出本指引时，连续按 5 次 Esc 即可直接跳过。",
    en: "Tip: If this guide appears again later (e.g. after reinstalling, switching devices, or clearing cache), press Esc 5 times in a row to skip it.",
  },
  material_workbench_materials_header: {
    zh: "耗材组合",
    en: "Material combination",
  },
  material_workbench_layers_header: {
    zh: "层数设置",
    en: "Layers",
  },
  material_workbench_use_converter: {
    zh: "使用转换器当前选择",
    en: "Use converter selection",
  },
  material_workbench_empty_hint: {
    zh: "请先选择至少一种耗材。",
    en: "Select at least one material first.",
  },
  material_gamut_title: {
    zh: "色域覆盖",
    en: "Gamut coverage",
  },
  material_gamut_description: {
    zh: "查看这个耗材组合能打印出 sRGB 中多大比例的颜色，以及每种耗材的贡献。",
    en: "See how much of the sRGB color range this material combination can print, and what each material adds.",
  },
  material_gamut_calculate: {
    zh: "计算覆盖率",
    en: "Calculate coverage",
  },
  material_gamut_calculating: {
    zh: "正在计算…",
    en: "Calculating…",
  },
  material_gamut_empty_state: {
    zh: "选择耗材组合后点击“计算覆盖率”。",
    en: "Choose a material combination, then select “Calculate coverage”.",
  },
  material_gamut_stale_hint: {
    zh: "设置已更改，下方结果对应的是之前的组合。",
    en: "Settings changed. The results below are for the previous combination.",
  },
  material_gamut_dynamic_first_run_hint: {
    zh: "动态模式首次计算需要构建候选目录，可能需要 10–30 秒；结果会保存，转换时直接复用。",
    en: "The first dynamic calculation builds the candidate catalog, which can take 10–30 s. It is saved and reused by conversion.",
  },
  material_gamut_failed: {
    zh: "覆盖率计算失败：{message}",
    en: "Coverage calculation failed: {message}",
  },
  material_gamut_result_label: {
    zh: "sRGB 覆盖率",
    en: "sRGB coverage",
  },
  material_gamut_result_detail: {
    zh: "触达 {reached} / {total} 个色彩单元（每格 {cell} ΔE），共 {colors} 种可打印颜色",
    en: "{reached} of {total} color cells reached ({cell} ΔE per cell) · {colors} printable colors",
  },
  material_gamut_exact_badge: {
    zh: "候选完整",
    en: "Complete candidates",
  },
  material_gamut_estimated_badge: {
    zh: "候选近似",
    en: "Approximate candidates",
  },
  material_gamut_exact_tooltip: {
    zh: "已保留全部可能叠层的颜色。匹配误差仍采用近邻估计。",
    en: "Colors from every possible stack are retained. Match error still uses a nearest-neighbor estimate.",
  },
  material_gamut_estimated_tooltip: {
    zh: "结果基于采样或分桶后保留的候选颜色，可能遗漏可达颜色。",
    en: "Results use sampled or bucketed candidate colors and may omit reachable colors.",
  },
  material_gamut_source_exhaustive_cache: {
    zh: "来自已保存的穷举缓存",
    en: "From the saved exhaustive cache",
  },
  material_gamut_source_saved_smart_cache: {
    zh: "来自已保存的智能缓存（{budget}）",
    en: "From the saved smart cache ({budget})",
  },
  material_gamut_source_quick_sample: {
    zh: "来自快速采样（{budget}，未保存）",
    en: "From a quick sample ({budget}, not saved)",
  },
  material_gamut_source_dynamic_catalog: {
    zh: "来自转换使用的动态层数目录",
    en: "From the dynamic-layer catalog conversion uses",
  },
  material_gamut_accuracy_header: {
    zh: "匹配误差估计",
    en: "Estimated match error",
  },
  material_gamut_accuracy_description: {
    zh: "以邻近可打印颜色估计平均色差（ΔE00），越小越接近；不保证为全局最小色差。",
    en: "Average ΔE00 estimated from nearby printable colors. Lower is closer; this is not a guaranteed global minimum.",
  },
  material_gamut_group_all: {
    zh: "全部 sRGB",
    en: "All sRGB",
  },
  material_gamut_group_neutral: {
    zh: "灰、黑、白",
    en: "Greys, black & white",
  },
  material_gamut_group_dark: {
    zh: "暗色",
    en: "Dark colors",
  },
  material_gamut_group_skin: {
    zh: "肤色",
    en: "Skin tones",
  },
  material_gamut_group_vivid: {
    zh: "鲜艳色",
    en: "Vivid colors",
  },
  material_gamut_group_short_neutral: {
    zh: "灰黑白",
    en: "Neutrals",
  },
  material_gamut_group_short_dark: {
    zh: "暗色",
    en: "Dark",
  },
  material_gamut_group_short_skin: {
    zh: "肤色",
    en: "Skin",
  },
  material_gamut_group_short_vivid: {
    zh: "鲜艳色",
    en: "Vivid",
  },
  material_gamut_delta_e_unit: {
    zh: "ΔE",
    en: "ΔE",
  },
  material_gamut_no_printable_colors: {
    zh: "无可打印颜色",
    en: "Nothing printable",
  },
  material_gamut_lightness_range: {
    zh: "L* {darkest} – {lightest}",
    en: "L* {darkest} – {lightest}",
  },
  material_gamut_lightness_label: {
    zh: "可打印亮度",
    en: "Printable lightness",
  },
  material_gamut_lightness_black: {
    zh: "黑",
    en: "Black",
  },
  material_gamut_lightness_white: {
    zh: "白",
    en: "White",
  },
  material_gamut_layer_caps_header: {
    zh: "层数越多，颜色越多",
    en: "More layers, more colors",
  },
  material_gamut_layer_caps_description: {
    zh: "叠层最多使用该层数时的覆盖率。",
    en: "Coverage when no stack is thicker than this.",
  },
  material_gamut_layer_cap_label: {
    zh: "最多 {count} 层",
    en: "Up to {count} layers",
  },
  material_gamut_contrib_header: {
    zh: "各耗材的贡献",
    en: "Contribution of each material",
  },
  material_gamut_contrib_description: {
    zh: "去掉某个耗材后各类颜色变差多少（在 {layers} 层下比较）。数字是色差增加量，底色越深损失越大。",
    en: "How much worse each color group gets without a material (compared at {layers} layers). Numbers are the rise in ΔE; darker cells mean a bigger loss.",
  },
  material_gamut_contrib_loading: {
    zh: "正在逐个比较耗材…",
    en: "Comparing materials one by one…",
  },
  material_gamut_contrib_failed: {
    zh: "耗材贡献计算失败，请重试。",
    en: "Could not compare the materials. Try again.",
  },
  material_gamut_contrib_baseline: {
    zh: "全部耗材",
    en: "All materials",
  },
  material_gamut_contrib_col_material: {
    zh: "耗材",
    en: "Material",
  },
  material_gamut_contrib_col_darkest: {
    zh: "最暗 L*",
    en: "Darkest L*",
  },
  material_gamut_contrib_col_coverage: {
    zh: "覆盖率",
    en: "Coverage",
  },
  material_gamut_contrib_no_change: {
    zh: "—",
    en: "—",
  },
  material_gamut_charts_header: {
    zh: "色彩分布",
    en: "Color distribution",
  },
  material_cache_title: {
    zh: "求解缓存",
    en: "Solver cache",
  },
  material_cache_description: {
    zh: "提前构建并保存候选颜色，转换时直接复用，避免首次转换时等待构建。",
    en: "Build and save candidate colors ahead of time so conversions reuse them instead of building them on the first run.",
  },
  material_cache_dynamic_title: {
    zh: "动态层数缓存",
    en: "Dynamic layer cache",
  },
  material_cache_dynamic_description: {
    zh: "动态层数会为范围内的每个层数构建候选，再用基板耗材补齐并合并成一个目录。预构建会同时保存这两部分，之后转换只需读取。",
    en: "Dynamic layer mode builds candidates for every layer count in the range, pads them with the backing material, and merges them into one catalog. Preparing saves both, so conversions only need to load them.",
  },
  material_cache_dynamic_status_checking: {
    zh: "检查中…",
    en: "Checking…",
  },
  material_cache_dynamic_status_ready: {
    zh: "已就绪",
    en: "Ready",
  },
  material_cache_dynamic_status_missing: {
    zh: "未预构建",
    en: "Not prepared",
  },
  material_cache_dynamic_status_error: {
    zh: "无法读取",
    en: "Unavailable",
  },
  material_cache_dynamic_layers_label: {
    zh: "已保存的逐层候选",
    en: "Saved per-layer candidates",
  },
  material_cache_dynamic_layers_value: {
    zh: "{saved} / {total} 个层数",
    en: "{saved} of {total} layer counts",
  },
  material_cache_dynamic_catalog_label: {
    zh: "合并目录",
    en: "Merged catalog",
  },
  material_cache_dynamic_catalog_value: {
    zh: "{size} MB · {time}",
    en: "{size} MB · {time}",
  },
  material_cache_dynamic_catalog_missing: {
    zh: "未保存",
    en: "Not saved",
  },
  material_cache_dynamic_partial_hint: {
    zh: "合并目录未保存，但已有 {saved} 个层数的候选可复用，转换时只需重新合并（约数秒）。",
    en: "The merged catalog isn't saved, but candidates for {saved} layer counts can be reused, so conversion only re-merges them (a few seconds).",
  },
  material_cache_dynamic_prepare_button: {
    zh: "预构建",
    en: "Prepare",
  },
  material_cache_dynamic_preparing: {
    zh: "正在预构建…",
    en: "Preparing…",
  },
  material_cache_dynamic_prepare_hint: {
    zh: "通常需要 10–40 秒，取决于耗材数量和层数范围。",
    en: "Usually takes 10–40 s, depending on the number of materials and the layer range.",
  },
  material_cache_dynamic_prepared: {
    zh: "预构建完成，用时 {seconds} 秒。",
    en: "Prepared in {seconds} s.",
  },
  material_cache_dynamic_already_prepared: {
    zh: "已经预构建过，无需重建。",
    en: "Already prepared. Nothing to rebuild.",
  },
  material_cache_dynamic_delete_button: {
    zh: "删除预构建缓存",
    en: "Delete prepared cache",
  },
  material_cache_dynamic_deleted: {
    zh: "预构建缓存已删除。",
    en: "Prepared cache deleted.",
  },
  material_cache_dynamic_nothing_deleted: {
    zh: "没有可删除的预构建缓存，手动智能缓存已保留。",
    en: "No prepared cache to delete. Manual smart caches were kept.",
  },
  material_cache_dynamic_confirm_delete: {
    zh: "删除为这组设置预构建的合并目录和逐层候选？下次转换会按需重新构建（首次会变慢）。",
    en: "Delete the merged catalog and per-layer candidates prepared for these settings? The next conversion rebuilds what it needs (slower the first time).",
  },
  material_cache_dynamic_failed: {
    zh: "操作失败，请检查耗材与缓存目录后重试。",
    en: "The operation failed. Check the materials and cache storage, then try again.",
  },
  btn_redo: { zh: "重做", en: "Redo" },
  btn_undo: { zh: "撤销", en: "Undo" },
  coating_global_plate_badge: { zh: "全盘全局", en: "Plate-Global" },
  effective_params_section_title: {
    zh: "生效导出参数与来源",
    en: "Effective Export Params & Sources",
  },
  inspector_badge_inherited: { zh: "继承全局", en: "Inherited" },
  inspector_badge_override: { zh: "对象覆盖", en: "Override" },
  inspector_global_advanced_hint: { zh: "轮廓加边、钥匙扣挂耳、冰箱贴、拼图、浮雕与掐丝珐琅属于对象独立参数，请在「对象设置」中按对象分别调节。", en: "Outline, keychain loop, fridge magnet, puzzle, relief, and cloisonné are per-object features. Switch to Object Settings to edit them for a selected object." },
  inspector_global_backing_title: { zh: "底板导出分离（全盘全局）", en: "Backing Separation (Plate-Global)" },
  inspector_global_banner: { zh: "当前修改作用于全盘默认参数；未单独覆盖的对象会自动继承。", en: "Changes update plate-wide defaults; objects without overrides inherit automatically." },
  inspector_global_color_title: { zh: "全局默认配色参数", en: "Global Color & Matching Defaults" },
  inspector_global_core_title: { zh: "全局默认核心参数", en: "Global Core Defaults" },
  inspector_object_coating_hint: { zh: "透明镀层属于全盘全局参数（会改变整盘 Z 高度），请在「全局设置 → 高级设置」中调节。", en: "Transparent coating is plate-global (shifts overall Z height). Edit it in Global Settings → Advanced." },
  inspector_object_color_title: { zh: "对象配色参数（可覆盖全局）", en: "Object Color & Matching (Overridable)" },
  inspector_object_core_title: { zh: "对象核心参数（可覆盖全局）", en: "Object Core Settings (Overridable)" },
  inspector_object_empty_guide_body: { zh: "请在左侧对象列表或排盘画布中点击对象，再编辑其专属变换、创意与覆盖参数；全盘共享参数请切换至「全局设置」。", en: "Select an object in the list or plate canvas to edit its transform, creative options, or overrides. Switch to Global Settings for plate-wide options." },
  inspector_object_empty_guide_title: { zh: "尚未选中对象", en: "No object selected" },
  inspector_object_switch_to_global: { zh: "前往全局设置", en: "Go to Global Settings" },
  inspector_object_z_plan_hidden_hint: { zh: "整盘物理 Z 层计划与导出预设为全盘全局设置，请在「全局设置 → 配置」中统一编辑。", en: "Plate Z Plan and export presets are plate-global. Edit them in Global Settings → Config." },
  inspector_override_summary_count: { zh: "当前对象有 {count} 项参数覆盖全局默认", en: "{count} parameter override(s) active on this object" },
  inspector_param_source_global: { zh: "继承全局", en: "Inherited" },
  inspector_param_source_override: { zh: "对象覆盖", en: "Override" },
  inspector_restore_all_inheritance_btn: { zh: "恢复全部继承", en: "Restore All Inherited" },
  inspector_restore_inherit_btn: { zh: "恢复继承", en: "Inherit" },
  inspector_scope_global: { zh: "全局设置", en: "Global Settings" },
  inspector_scope_object: { zh: "对象设置", en: "Object Settings" },
  inspector_scope_switch_label: { zh: "参数作用域", en: "Parameter Scope" },
  inspector_view_bg_label: { zh: "画布背景色", en: "Viewport Background" },
  inspector_view_bg_placeholder: { zh: "默认主题背景", en: "Theme default" },
  inspector_view_bg_reset: { zh: "恢复默认", en: "Reset" },
  inspector_view_display_title: { zh: "画布显示（仅视图，不影响导出）", en: "Viewport Display (View-only, never exported)" },
  inspector_global_geometry_title: { zh: "结构、尺寸与底板", en: "Structure, Size & Backing" },
  inspector_global_print_width_label: { zh: "打印宽度（全部对象）", en: "Print Width (All Objects)" },
  inspector_global_apply_all: { zh: "应用全部 ({count})", en: "Apply ({count})" },
  inspector_global_set_default: { zh: "设为默认", en: "Set Default" },
  inspector_view_opacity_label: { zh: "预览透明度", en: "Preview Opacity" },
  layout_arrange: { zh: "自动排版", en: "Arrange" },
  layout_canvas: { zh: "打印盘排版画布", en: "Build plate layout canvas" },
  layout_coordinates: { zh: "盘左下角为原点，X 向右、Y 向上；位置和旋转均以对象中心为锚点，正角逆时针。", en: "Origin: plate bottom-left; X right, Y up. Position and rotation use the object centre. Positive rotation is counterclockwise." },
  layout_empty: { zh: "导入对象或从待排列表放入打印盘", en: "Import artwork or place a pending object on the plate" },
  layout_gap: { zh: "间距", en: "Gap" },
  layout_height: { zh: "高度 (mm)", en: "Height (mm)" },
  layout_image_unavailable: { zh: "原资产暂无法显示", en: "Artwork cannot be displayed" },
  layout_lock_ratio: { zh: "锁定宽高比", en: "Lock aspect ratio" },
  layout_mm: { zh: "mm", en: "mm" },
  layout_out_of_bounds: { zh: "超出打印盘", en: "Outside build plate" },
  layout_overlapping_bounds: { zh: "包围框重叠（保守检查）", en: "Overlapping bounds (conservative check)" },
  layout_rotation: { zh: "旋转 (°)", en: "Rotation (°)" },
  layout_transform: { zh: "位置与尺寸", en: "Position and size" },
  layout_view: { zh: "排版", en: "Layout" },
  layout_width: { zh: "宽度 (mm)", en: "Width (mm)" },
  layout_working_image: { zh: "工作图排版", en: "Working artwork layout" },
  layout_zoom_in: { zh: "放大视图", en: "Zoom in" },
  layout_zoom_out: { zh: "缩小视图", en: "Zoom out" },
  layout_reset_view: { zh: "重置视图", en: "Reset view" },
  layout_x_direction: { zh: "X →", en: "X →" },
  layout_y_direction: { zh: "Y ↑", en: "Y ↑" },
  mat_versions_secondary_badge: {
    zh: "参数二校",
    en: "Secondary Cal",
  },
  plate_layer_preview_empty: {
    zh: "当前热床暂无已放置对象，请先导入对象。",
    en: "No objects placed on the build plate yet. Import an object first.",
  },
  plate_layer_preview_generate_btn: {
    zh: "生成整盘所有对象预览",
    en: "Preview All Plate Objects",
  },
  plate_layer_preview_layers_title: {
    zh: "整盘分层预览",
    en: "Whole-Plate Layer Preview",
  },
  plate_layer_preview_loading: {
    zh: "正在合成整盘预览与分层图像…",
    en: "Compositing whole-plate preview and layers…",
  },
  plate_layer_preview_open_btn: {
    zh: "打开整盘放大预览",
    en: "Open Whole-Plate Preview",
  },
  plate_layer_preview_partial: {
    zh: "已就绪 {ready}/{total} 个对象，可点击下方按钮补齐整盘预览。",
    en: "{ready}/{total} objects ready. Generate remaining objects for a complete plate preview.",
  },
  plate_layer_preview_ready: {
    zh: "整盘预览已就绪（{ready}/{total} 个对象）",
    en: "Whole-plate preview ready ({ready}/{total} objects)",
  },
  plate_layer_preview_title: {
    zh: "整盘预览",
    en: "Whole-Plate Preview",
  },
  plate_layer_preview_unmatched: {
    zh: "整盘对象尚未生成预览，请点击下方按钮或「预览」。",
    en: "Plate objects have not been previewed yet. Click Preview to generate.",
  },
  plate_material_versions_label: {
    zh: "已绑定耗材版本",
    en: "Pinned Material Versions",
  },
  plate_preview_progress: {
    zh: "正在生成整盘预览 ({completed}/{total})…",
    en: "Generating plate preview ({completed}/{total})…",
  },
  plate_z_plan_apply: {
    zh: "应用 Z 边界",
    en: "Apply Z-Plan",
  },
  plate_z_plan_backing_step: {
    zh: "底板步进层高 (mm)",
    en: "Backing step height (mm)",
  },
  plate_z_plan_boundaries_label: {
    zh: "Z 边界列表 (µm)",
    en: "Z boundaries (µm)",
  },
  plate_z_plan_clear: {
    zh: "恢复自动",
    en: "Reset to Auto",
  },
  plate_z_plan_generate_preset: {
    zh: "按当前参数生成并锁定",
    en: "Generate & Lock from Settings",
  },
  plate_z_plan_hint: {
    zh: "单位为整数微米（µm），从 0 严格递增。光学显色层须匹配校准层高，底板段总厚须等于底板厚度。",
    en: "Integer micrometres (µm), strictly increasing from 0. Optical colour layers must match calibrated layer height and backing intervals must sum to backing thickness.",
  },
  plate_z_plan_mode_auto: {
    zh: "自动分层",
    en: "Automatic",
  },
  plate_z_plan_mode_explicit: {
    zh: "已锁定共享 Z 计划",
    en: "Locked Shared Z-Plan",
  },
  plate_z_plan_title: {
    zh: "共享整盘 Z 层计划",
    en: "Shared Plate Z-Layer Plan",
  },
  pre_export_checklist_section_title: {
    zh: "导出前检查清单",
    en: "Pre-Export Checklist",
  },
  project_delete: { zh: "删除对象", en: "Delete object" },
  project_duplicate: { zh: "复制", en: "Duplicate" },
  project_import_object: { zh: "导入新对象", en: "Import new object" },
  project_import_objects: { zh: "导入新对象", en: "Import objects" },
  project_no_selection: { zh: "未选中对象", en: "No object selected" },
  project_objects: { zh: "项目对象", en: "Project objects" },
  project_on_plate: { zh: "在盘", en: "On plate" },
  project_operation_failed: { zh: "对象操作未完成", en: "Object operation could not complete" },
  project_pending: { zh: "待排", en: "Pending" },
  project_plate_batch_unsupported: {
    zh: "当前处于批量模式且盘上有多个对象；请先退出批量模式后再整盘导出，或切换到单图批量流程。",
    en: "Batch mode cannot run while multiple objects are placed on the build plate. Exit batch mode for whole-plate export.",
  },
  project_plate_color_card_unsupported: {
    zh: "对象「{names}」使用了色卡建模模式；整盘合包导出与锁定 Z 计划暂不支持色卡模式。请切换建模模式，或仅保留该对象并恢复自动分层后单独导出色卡。",
    en: "Color-card modeling mode is enabled on \"{names}\". Whole-plate export and locked Z-plans do not support color-card mode; change modeling mode or isolate this object with automatic layers.",
  },
  project_plate_large_format_unsupported: {
    zh: "对象「{names}」已启用大画幅分块；当前整盘导出不支持大画幅分块。请关闭大画幅后再整盘导出，或仅保留该对象并恢复自动分层后单独生成分块 ZIP。",
    en: "Large-format tiling is enabled on \"{names}\". Whole-plate export does not support large-format tiling; turn off large-format mode or isolate this object with automatic layers to export a tiled ZIP.",
  },
  project_plate_model_surface_unsupported: {
    zh: "对象「{names}」已启用模型覆面；整盘合包导出暂不支持模型覆面。请使用独立的「模型贴图」工作区，或仅保留该对象并恢复自动分层后导出。",
    en: "Model-surface overlay is enabled on \"{names}\". Whole-plate export does not support model-surface overlay; use the dedicated Model Texture workspace or isolate this object with automatic layers.",
  },
  project_plate_no_placed_objects: {
    zh: "当前打印盘上没有可导出的对象；请先将待放区中的对象放回打印盘后再导出。",
    en: "No objects are placed on the build plate. Move at least one pending object onto the plate before exporting.",
  },
  project_plate_separate_backing_output_unsupported: {
    zh: "当前底板输出设为「导出为独立工程 (ZIP)」；整盘导出与锁定 Z 计划仅支持同工程合包输出。请将底板输出切换为「同工程」或恢复自动分层后单独导出。",
    en: "Separate-project backing ZIP output is not supported with whole-plate export or a locked Z-plan. Switch backing output to Same Project or isolate the object with automatic layers.",
  },
  project_plate_z_feature_cloisonne: {
    zh: "掐丝",
    en: "Cloisonne",
  },
  project_plate_z_feature_coating: {
    zh: "表面覆膜",
    en: "Coating",
  },
  project_plate_z_feature_fridge_magnet: {
    zh: "冰箱贴磁铁槽",
    en: "Fridge Magnet",
  },
  project_plate_z_feature_loop: {
    zh: "挂件环",
    en: "Hanging Loop",
  },
  project_plate_z_feature_outline: {
    zh: "外轮廓描边",
    en: "Outline",
  },
  project_plate_z_feature_relief: {
    zh: "浮雕",
    en: "Relief",
  },
  project_plate_z_feature_separate_backing: {
    zh: "分离底板",
    en: "Separate Backing",
  },
  project_plate_z_feature_sparse_infill: {
    zh: "底板非 100% 填充",
    en: "Sparse Backing Infill",
  },
  project_plate_z_features_unsupported: {
    zh: "对象「{names}」启用了锁定 Z 计划暂不支持的几何特性（{features}）。请先关闭这些特性，或在「堆叠」中恢复自动分层后再导出。",
    en: "Object(s) \"{names}\" use geometry features not yet supported by a locked Z-plan ({features}). Turn off those features or reset to automatic layers in the Stack tab.",
  },
  project_plate_z_output_unsupported: {
    zh: "当前生成模式无法使用锁定的 Z 计划。请关闭当前特殊模式，或在「堆叠」中恢复自动分层。",
    en: "This output mode cannot use the locked Z-plan. Turn off the special mode or reset to automatic layers in the Stack tab.",
  },
  project_replace_object: { zh: "替换对象", en: "Replace object" },
  project_wait_operation: { zh: "请等待当前对象操作结束后重试。", en: "Wait for the current object operation, then retry." },
  studio_effective_params_title: { zh: "当前生效参数", en: "Effective parameters" },
  studio_feature_disabled: { zh: "未开启", en: "OFF" },
  studio_feature_enabled: { zh: "已开启", en: "ON" },
  studio_pre_export_checklist: { zh: "导出前校验清单", en: "Pre-export checklist" },
  studio_select_object_hint: { zh: "请先在左侧或画布中选中一个对象。", en: "Select an object on the plate or list first." },
  viewer_mode_overall: {
    zh: "整体预测色",
    en: "Overall Predicted",
  },
  viewer_overall_open_btn: {
    zh: "打开整体预测预览",
    en: "Open Overall Preview",
  },
  viewer_overall_status_loading: {
    zh: "正在生成预测预览…",
    en: "Generating predicted preview…",
  },

  // Additional studio/plate i18n keys (dotted & nested)
  project_plate_puzzle_unsupported: {
    zh: "对象「{names}」已启用拼图定制；当前整盘多对象合包导出暂不支持拼图分块。请先关闭拼图开关后再整盘导出，或移出其余对象后单独生成拼图 3MF。",
    en: "Puzzle mode is enabled on \"{names}\". Whole-plate multi-object export does not support Puzzle objects yet; disable Puzzle for whole-plate export or isolate this object to generate a standalone Puzzle 3MF.",
  },
  project_plate_z_puzzle_unsupported: {
    zh: "对象「{names}」已启用拼图定制。请关闭拼图以使用锁定的 Z 计划，或将该对象单独放在盘上并恢复自动分层后生成拼图。",
    en: "Puzzle mode is enabled on \"{names}\". Turn off Puzzle to use the locked Z-plan, or isolate the Puzzle object and reset to automatic layers to export it.",
  },
  project_to_pending: { zh: "移出盘", en: "Move off plate" },
  project_to_plate: { zh: "放入盘", en: "Place on plate" },
  stack_build_plate_badge: {
    zh: "打印床 Z=0",
    en: "Bed Z=0",
  },
  stack_face_double_label: {
    zh: "双面（上下双观赏面，中间底板）",
    en: "Double-sided (Dual viewing faces, middle backing)",
  },
  stack_face_down_label: {
    zh: "面朝下（观赏面在 Z=0 打印床侧）",
    en: "Face-down (Viewing surface at Z=0 build plate)",
  },
  stack_face_orientation_label: {
    zh: "打印朝向",
    en: "Print Orientation",
  },
  stack_face_up_label: {
    zh: "面朝上（观赏面在顶部）",
    en: "Face-up (Viewing surface on top)",
  },
  stack_no_active_object: {
    zh: "当前未选中任何对象，请在左侧列表或排盘画布中选择对象以查看其层堆叠。",
    en: "No active object selected. Select an object from the list or plate canvas to inspect its layer stack.",
  },
  stack_padding_badge: {
    zh: "补层",
    en: "Padding",
  },
  stack_physical_order_label: {
    zh: "物理打印 Z 序（Z=0 向上）",
    en: "Physical Z Order (Z=0 ↑)",
  },
  stack_stale_preview_notice: {
    zh: "层数、层高或色彩模式已变更，当前堆叠基于旧预览采样，请重新生成预览以同步。",
    en: "Layer count, layer height, or color mode changed; stack reflects the previous preview. Re-run preview to sync.",
  },
  stack_top_face_badge: {
    zh: "顶面",
    en: "Top Face",
  },
  stack_total_height_label: {
    zh: "物理总高度",
    en: "Total Physical Height",
  },
  stack_viewing_face_badge: {
    zh: "观赏面",
    en: "Viewing Face",
  },
  stack_z_plan_locked_badge: {
    zh: "已锁定盘面 Z",
    en: "Locked Plate Z",
  },
  "studio.tab.advanced": { zh: "高级设置", en: "Advanced" },
  "studio.tab.color": { zh: "颜色", en: "Color" },
  "studio.tab.config": { zh: "配置", en: "Config" },
};

const CORE_TRANSLATION_KEYS = new Set(Object.keys(translations));

let translationVersion = 0;
const translationListeners = new Set<() => void>();

export function registerDomainTranslations(
  dict: Readonly<Record<string, TranslationEntry>>,
): void {
  let changed = false;
  for (const [key, entry] of Object.entries(dict)) {
    if (translations[key] !== entry) {
      translations[key] = entry;
      changed = true;
    }
  }
  if (changed) {
    translationVersion += 1;
    for (const listener of translationListeners) {
      listener();
    }
  }
}

/**
 * Test-only helper: removes all dynamically registered domain dictionaries,
 * restoring `translations` to the exact Core-only cold-start dictionary.
 */
export function resetToCoreTranslationsForTesting(): void {
  let changed = false;
  for (const key of Object.keys(translations)) {
    if (!CORE_TRANSLATION_KEYS.has(key)) {
      delete translations[key];
      changed = true;
    }
  }
  if (changed) {
    translationVersion += 1;
    for (const listener of translationListeners) {
      listener();
    }
  }
}

export function subscribeTranslations(listener: () => void): () => void {
  translationListeners.add(listener);
  return () => {
    translationListeners.delete(listener);
  };
}

export function getTranslationVersion(): number {
  return translationVersion;
}
