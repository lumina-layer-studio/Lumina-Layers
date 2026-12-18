import type { TranslationEntry } from "../translations";

export const cloudCatalogTranslations: Record<string, TranslationEntry> = {
  cloud_library_update: { zh: "更新", en: "Update" },
  cloud_library_results: { zh: "匹配结果", en: "Results" },
  cloud_library_results_count: { zh: "共 {count} 项", en: "{count} items" },
  cloud_library_loading_index: { zh: "正在加载剩余目录…", en: "Loading remaining catalog…" },
  lut_sync_refresh_btn: {
    zh: "刷新云端目录",
    en: "Refresh Catalog",
  },
  lut_sync_load_more_btn: {
    zh: "加载更多",
    en: "Load More",
  },
  lut_sync_status_failed: {
    zh: "读取云端 LUT 库失败",
    en: "Failed to load cloud LUT library",
  },
  lut_sync_catalog_not_configured: {
    zh: "尚未配置云端 LUT 库，本地 LUT 仍可离线使用。可在「来源设置」中选择 GitHub 目录或自定义镜像。",
    en: "Cloud LUT catalog is not configured. Local LUTs remain available offline; choose GitHub catalog or a custom mirror in Source settings.",
  },
  lut_sync_catalog_refresh_success: {
    zh: "云端 LUT 目录已刷新。",
    en: "Cloud LUT catalog refreshed.",
  },
  lut_sync_search_placeholder: {
    zh: "搜索品牌、LUT 名称、原料颜色或作者",
    en: "Search by brand, LUT name, or color set",
  },
  lut_sync_install_btn: {
    zh: "下载到本地",
    en: "Download",
  },
  lut_sync_install_failed: {
    zh: "LUT 下载失败",
    en: "LUT download failed",
  },
  lut_sync_package_size_label: {
    zh: "体积",
    en: "Size",
  },
  lut_sync_catalog_state_label: {
    zh: "状态",
    en: "Status",
  },
  lut_sync_local_path_label: {
    zh: "本地路径",
    en: "Local Path",
  },
  lut_sync_unknown: {
    zh: "未知",
    en: "Unknown",
  },
  mat_sync_title: {
    zh: "云端耗材库",
    en: "Cloud Material Library",
  },
  mat_sync_catalog_count_label: {
    zh: "云端条目",
    en: "Cloud Items",
  },
  mat_sync_index_state_label: {
    zh: "索引状态",
    en: "Index",
  },
  mat_sync_installed_count_label: {
    zh: "已安装",
    en: "Installed",
  },
  mat_sync_update_count_label: {
    zh: "可更新",
    en: "Updates",
  },
  mat_sync_last_sync_label: {
    zh: "上次同步",
    en: "Last Sync",
  },
  mat_sync_last_sync_inline: {
    zh: "本地索引更新时间：{time}",
    en: "Local index updated: {time}",
  },
  mat_sync_state_missing: {
    zh: "未建立",
    en: "Missing",
  },
  mat_sync_state_ready: {
    zh: "正常",
    en: "Ready",
  },
  mat_sync_state_invalid: {
    zh: "异常",
    en: "Invalid",
  },
  mat_sync_state_unknown: {
    zh: "未知",
    en: "Unknown",
  },
  mat_sync_refresh_btn: {
    zh: "刷新云端目录",
    en: "Refresh Catalog",
  },
  mat_sync_status_failed: {
    zh: "读取云端耗材库失败",
    en: "Failed to load cloud material library",
  },
  mat_sync_catalog_not_configured: {
    zh: "尚未配置云端耗材库，本地耗材仍可离线使用。可在「来源设置」中选择 GitHub 目录或自定义镜像。",
    en: "Cloud material catalog is not configured. Local materials remain available offline; choose GitHub catalog or a custom mirror in Source settings.",
  },
  mat_sync_catalog_refresh_success: {
    zh: "云端耗材目录已刷新。",
    en: "Cloud material catalog refreshed.",
  },
  mat_sync_refresh_success: {
    zh: "云端耗材同步完成。",
    en: "Cloud material sync completed.",
  },
  mat_sync_refresh_failed: {
    zh: "云端耗材同步失败",
    en: "Cloud material sync failed",
  },
  mat_sync_search_placeholder: {
    zh: "搜索品牌、系列、包装色号或作者",
    en: "Search by brand, packaging name, or color code",
  },
  mat_sync_filter_group_label: {
    zh: "云端耗材筛选",
    en: "Cloud material filters",
  },
  mat_sync_filter_all: {
    zh: "全部",
    en: "All",
  },
  mat_sync_filter_official: {
    zh: "官方",
    en: "Official",
  },
  mat_sync_filter_not_installed: {
    zh: "未安装",
    en: "Not Installed",
  },
  mat_sync_filter_updates: {
    zh: "可更新",
    en: "Updates",
  },
  mat_sync_filter_installed: {
    zh: "已安装",
    en: "Installed",
  },
  mat_sync_install_btn: {
    zh: "下载到本地",
    en: "Download",
  },
  mat_sync_update_btn: {
    zh: "更新到 {revisionId}",
    en: "Update to {revisionId}",
  },
  mat_sync_installed_btn: {
    zh: "已安装",
    en: "Installed",
  },
  mat_sync_local_available_btn: {
    zh: "本地已有版本",
    en: "Local revision available",
  },
  mat_sync_official_password_required_btn: {
    zh: "需要官方密码",
    en: "Official password required",
  },
  mat_sync_install_success: {
    zh: "耗材已下载并安装到本地。",
    en: "Material downloaded and installed locally.",
  },
  mat_sync_install_failed: {
    zh: "耗材下载失败",
    en: "Material download failed",
  },
  mat_sync_catalog_state_label: {
    zh: "状态",
    en: "Status",
  },
  mat_sync_catalog_state_not_installed: {
    zh: "未安装",
    en: "Not installed",
  },
  mat_sync_catalog_state_installed: {
    zh: "已安装",
    en: "Installed",
  },
  mat_sync_catalog_state_update_available: {
    zh: "与本地当前版本不同",
    en: "Different from your current version",
  },
  mat_sync_catalog_state_local_available: {
    zh: "本地已有版本",
    en: "Local revision available",
  },
  mat_sync_access_denied: {
    zh: "{count} 个耗材目录无法读取。以管理员身份下载后可能出现此问题。请恢复这些目录的父级权限继承，或用普通权限重新导入耗材。",
    en: "{count} material folders cannot be read. This can happen after downloading as administrator. Restore inherited permissions on the listed folders or import the materials again with a standard account.",
  },
  mat_sync_catalog_state_local_missing: {
    zh: "本地文件缺失",
    en: "Local files missing",
  },
  mat_sync_local_section_hint: {
    zh: "更新耗材后会保留旧版本；如果新版本效果不理想，可以一键回滚。",
    en: "Older revisions are kept after an update, so you can roll back if the new one does not work well.",
  },
  mat_sync_local_section_expand: {
    zh: "展开",
    en: "Show",
  },
  mat_sync_local_section_collapse: {
    zh: "收起",
    en: "Hide",
  },
  mat_sync_local_current_revision: {
    zh: "当前版本 {revision} · 更新于 {time}",
    en: "Current {revision} · updated {time}",
  },
  mat_sync_channel_label: {
    zh: "发布频道",
    en: "Channel",
  },
  mat_sync_channel_official: {
    zh: "官方频道",
    en: "Official",
  },
  mat_sync_channel_community: {
    zh: "社区频道",
    en: "Community",
  },
  mat_sync_channel_team: {
    zh: "团队频道",
    en: "Team",
  },
  mat_sync_fit_error_label: {
    zh: "拟合误差",
    en: "Fit Error",
  },
  mat_sync_fit_error_hint: {
    zh: "平均色差 ΔE，数值越低越准确：不超过 {excellent} 为优秀，不超过 {high} 为良好，超过 {high} 为偏高。",
    en: "Mean color difference (ΔE); lower is more accurate: up to {excellent} is excellent, up to {high} is good, above {high} is high.",
  },
  mat_sync_fit_error_value: {
    zh: "ΔE {value}",
    en: "ΔE {value}",
  },
  mat_sync_fit_error_grade_excellent: {
    zh: "优秀",
    en: "Excellent",
  },
  mat_sync_fit_error_grade_good: {
    zh: "良好",
    en: "Good",
  },
  mat_sync_fit_error_grade_high: {
    zh: "偏高",
    en: "High",
  },
  mat_sync_fit_error_missing: {
    zh: "未提供",
    en: "Not provided",
  },
  mat_sync_fit_error_verifications: {
    zh: "{count} 次验证",
    en: "{count} verifications",
  },
  mat_sync_page_range_inline: {
    zh: "第 {from}–{to} 条，共 {total} 条",
    en: "{from}–{to} of {total}",
  },
  mat_sync_full_catalog_failed: {
    zh: "按安装状态筛选需要读取完整云端目录，但这次读取失败了。",
    en: "Filtering by install status needs the full cloud catalog, but it could not be loaded.",
  },
  mat_sync_full_catalog_retry_btn: {
    zh: "重试",
    en: "Retry",
  },
  mat_sync_dismiss_btn: {
    zh: "关闭提示",
    en: "Dismiss",
  },
  mat_sync_catalog_empty: {
    zh: "没有匹配的云端耗材。",
    en: "No matching cloud materials.",
  },
  mat_sync_admin_section_title: {
    zh: "贡献者 / 管理员入口",
    en: "Contributor / Admin",
  },
  mat_sync_upload_title: {
    zh: "测试服务器上传与审批",
    en: "Test Server Upload & Approval",
  },
  mat_sync_upload_empty: {
    zh: "上传耗材包后，可用官方密码批准为 official 耗材。",
    en: "After uploading a material package, approve it as official with the official password.",
  },
  mat_sync_upload_btn: {
    zh: "上传耗材包",
    en: "Upload Package",
  },
  mat_sync_upload_success: {
    zh: "耗材包已上传到待审核队列。",
    en: "Material package uploaded to the review queue.",
  },
  mat_sync_upload_failed: {
    zh: "耗材包上传失败",
    en: "Material package upload failed",
  },
  mat_sync_approve_official_btn: {
    zh: "批准为官方耗材",
    en: "Approve as Official",
  },
  mat_sync_approve_success: {
    zh: "耗材包已批准为官方耗材。",
    en: "Material package approved as official.",
  },
  mat_sync_approve_failed: {
    zh: "官方耗材审批失败",
    en: "Official approval failed",
  },
  mat_sync_approve_existing_title: {
    zh: "审批已有云端耗材",
    en: "Approve Existing Cloud Materials",
  },
  mat_sync_approve_existing_empty: {
    zh: "在上方云端耗材卡片勾选非 official 耗材后，可在这里批准为官方耗材。",
    en: "Select non-official cloud material cards above, then approve them as official here.",
  },
  mat_sync_approve_selected_summary: {
    zh: "已选择 {count} 个云端耗材，审批后会进入 official 频道。",
    en: "{count} cloud materials selected. Approval will publish them to the official channel.",
  },
  mat_sync_approve_selected_btn: {
    zh: "批准选中云端耗材为官方",
    en: "Approve Selected Cloud Materials",
  },
  mat_sync_approve_selected_success: {
    zh: "已将 {count} 个云端耗材批准为官方耗材。",
    en: "Approved {count} cloud materials as official.",
  },
  mat_sync_approve_package_path_invalid: {
    zh: "无法解析所选云端耗材的包路径。",
    en: "Could not resolve the selected cloud material package path.",
  },
  mat_sync_official_password_placeholder: {
    zh: "官方审批密码",
    en: "Official approval password",
  },
  mat_sync_package_path_label: {
    zh: "包路径",
    en: "Package Path",
  },
  mat_sync_package_size_label: {
    zh: "体积",
    en: "Size",
  },
  mat_sync_material_id_label: {
    zh: "耗材 ID",
    en: "Material ID",
  },
  mat_sync_revision_label: {
    zh: "版本",
    en: "Revision",
  },
  mat_sync_content_fingerprint_label: {
    zh: "内容指纹",
    en: "Fingerprint",
  },
  mat_sync_select_catalog_item_label: {
    zh: "选择云端耗材「{materialName}」",
    en: 'Select cloud material "{materialName}"',
  },
  mat_sync_rollback_btn: {
    zh: "回滚到 {revisionId}",
    en: "Rollback to {revisionId}",
  },
  mat_sync_rollback_success: {
    zh: "耗材版本已回滚。",
    en: "Material revision rolled back.",
  },
  mat_sync_rollback_failed: {
    zh: "耗材版本回滚失败",
    en: "Material rollback failed",
  },
};
