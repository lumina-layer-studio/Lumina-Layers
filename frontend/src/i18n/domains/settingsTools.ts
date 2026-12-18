import type { TranslationEntry } from "../translations";

export const settingsToolsTranslations: Record<string, TranslationEntry> = {
  "settings.filament_market_auto": { zh: "跟随界面语言", en: "Match UI language" },
  "settings.filament_market_cn": { zh: "中国大陆包装", en: "Mainland China" },
  "settings.filament_market_international": { zh: "国际包装", en: "International" },
  bug_report_modal_description_label: {
    zh: "问题描述",
    en: "Describe the problem",
  },
  bug_report_modal_description_placeholder: {
    zh: "请详细描述发生了什么、你期望发生什么、复现步骤……",
    en: "What happened, what did you expect, and how can I reproduce it?",
  },
  bug_report_modal_needs_reply: {
    zh: "需要人工回复 / 修复后通知我",
    en: "Need a reply / notify me when fixed",
  },
  bug_report_modal_contact_label: {
    zh: "联系方式（邮箱、QQ 或微信）",
    en: "Contact (email, QQ, or WeChat)",
  },
  bug_report_modal_diagnostics_only: {
    zh: "仅上报诊断信息，无需回复",
    en: "Send diagnostics only, no reply needed",
  },
  bug_report_modal_screenshot_label: {
    zh: "截图（可选）",
    en: "Screenshot (optional)",
  },
  bug_report_modal_screenshot_hint: {
    zh: "支持 PNG、JPG、WebP 或 GIF。",
    en: "PNG, JPG, WebP, or GIF.",
  },
  bug_report_modal_screenshot_attached_label: {
    zh: "已附加截图",
    en: "Attached screenshot",
  },
  bug_report_modal_screenshot_remove: {
    zh: "移除截图",
    en: "Remove screenshot",
  },
  bug_report_modal_context_disclosure: {
    zh: "已自动收集的信息（点击展开）",
    en: "Automatically collected info (click to expand)",
  },
  bug_report_modal_context_summary_none: {
    zh: "当前没有可用的上下文信息。",
    en: "No context information available right now.",
  },
  bug_report_modal_context_active_tab: {
    zh: "标签",
    en: "Tab",
  },
  bug_report_modal_context_color_mode: {
    zh: "颜色模式",
    en: "Color mode",
  },
  bug_report_modal_context_lut: {
    zh: "LUT",
    en: "LUT",
  },
  bug_report_modal_context_recent_actions: {
    zh: "近期操作",
    en: "Recent actions",
  },
  bug_report_modal_context_recent_errors: {
    zh: "近期接口错误",
    en: "Recent API errors",
  },
  bug_report_modal_privacy_note: {
    zh: "发送工单会上传完整诊断信息、错误记录、软件设置和工作流数据，以及已导入的原图、SVG、模型、批量文件、LUT、材料档案、生成文件和截图。数据会按原样保存并提交到 Lumina Studio 官方问题收集服务，用于复现和处理问题。",
    en: "Sending a ticket uploads complete diagnostics, error logs, settings and workflow data, together with imported images, SVGs, models, batch files, LUTs, material archives, generated files and screenshots. The data is saved and sent unchanged to the official Lumina Studio bug collection service to reproduce and resolve the issue.",
  },
  bug_report_modal_submit: {
    zh: "发送",
    en: "Send",
  },
  bug_report_modal_cancel: {
    zh: "取消",
    en: "Cancel",
  },
  bug_report_toast_success: {
    zh: "已收到，谢谢。工单号：{{ticket}}",
    en: "Thanks, I got it. Ticket: {{ticket}}",
  },
  bug_report_toast_error: {
    zh: "提交失败，请稍后再试。",
    en: "Submission failed, please retry.",
  },
  bug_report_fallback_intro: {
    zh: "如果多次失败，请复制下面的反馈内容，通过邮箱或即时通讯发给开发者。",
    en: "If submission keeps failing, copy the report below and send it to the developer by email or chat.",
  },
  bug_report_fallback_copy: {
    zh: "复制反馈内容",
    en: "Copy report",
  },
  bug_report_fallback_copied: {
    zh: "反馈内容已复制",
    en: "Report copied",
  },
  bug_report_fallback_copy_failed: {
    zh: "自动复制失败，请手动选中文本复制。",
    en: "Automatic copy failed. Select the report text and copy it manually.",
  },
  bug_report_fallback_mailto: {
    zh: "用默认邮箱发送",
    en: "Send with default mail app",
  },
  bug_report_fallback_qq_mail: {
    zh: "打开 QQ 邮箱",
    en: "Open QQ Mail",
  },
  bug_report_toast_saved_locally: {
    zh: "报告已保存在本机。工单号：{{ticket}}",
    en: "The report was saved on this device. Ticket: {{ticket}}",
  },
  bug_report_upload_pending: {
    zh: "正在上传到官方问题收集服务，可以直接关闭此对话框，上传会在后台继续。",
    en: "Uploading to the official bug collection service. You can close this dialog; the upload continues in the background.",
  },
  bug_report_upload_pending_slow: {
    zh: "上传比平时慢，仍在后台继续。可以关闭对话框，稍后用工单号联系开发者确认。",
    en: "The upload is slower than usual and continues in the background. You can close this dialog and quote the ticket id to the developers later.",
  },
  bug_report_upload_submitted: {
    zh: "已上传到官方问题收集服务，开发者会根据工单号跟进。",
    en: "Uploaded to the official bug collection service. The developers will follow up using the ticket id.",
  },
  bug_report_upload_failed: {
    zh: "上传到官方问题收集服务失败，报告仍保存在本机。可以稍后重试，或用下面的方式手动发送。",
    en: "Uploading to the official bug collection service failed. The report is still saved on this device; retry later or send it manually below.",
  },
  bug_report_upload_disabled: {
    zh: "反馈上传已关闭，完整报告仅保存在本地。请勿公开完整报告。",
    en: "Uploads are disabled. The full report is stored locally. Keep it private.",
  },
  bug_report_upload_held_back: {
    zh: "以下文件太大或格式不支持，未上传，只保存在本机：{files}",
    en: "These files were too large or unsupported and stay only on this device: {files}",
  },
  bug_report_upload_retry: {
    zh: "重试上传",
    en: "Retry upload",
  },
  bug_report_collection_incomplete: {
    zh: "资料采集不完整：部分源文件或诊断数据未能保存。请检查本机文件和可用磁盘空间，再重新采集提交。",
    en: "Data collection is incomplete: some source files or diagnostics could not be saved. Check the local files and available disk space, then collect and submit again.",
  },
  bug_report_recapture: {
    zh: "重新采集并提交全部资料",
    en: "Collect and submit all data again",
  },
  bug_report_upload_retrying: {
    zh: "正在重试…",
    en: "Retrying…",
  },
  bug_report_upload_retry_failed: {
    zh: "仍然失败，请稍后再试。",
    en: "Still failing. Please try again later.",
  },
  bug_report_success_ticket_label: {
    zh: "工单号",
    en: "Ticket ID",
  },
  bug_report_success_copy: {
    zh: "复制",
    en: "Copy",
  },
  bug_report_success_copied: {
    zh: "已复制",
    en: "Copied",
  },
  bug_report_success_copy_failed: {
    zh: "自动复制失败，请手动选中工单号复制。",
    en: "Automatic copy failed. Select the ticket id and copy it manually.",
  },
  bug_report_success_original_attached: {
    zh: "转换原图已按原始字节随工单保存。",
    en: "The converter source image was saved byte-for-byte with the ticket.",
  },
  bug_report_success_original_session_fallback: {
    zh: "转换原图已从当前转换会话恢复并随工单保存。",
    en: "The converter source image was recovered from the current session and saved with the ticket.",
  },
  bug_report_success_original_not_applicable: {
    zh: "本次没有单独的转换原图；其他已上传源文件会随工单保存。",
    en: "There is no separate converter image; other uploaded source files are saved with the report.",
  },
  bug_report_success_original_too_large: {
    zh: "旧版本客户端因大小限制省略了原图；请更新后重新提交以附带完整源文件。",
    en: "An older client omitted the original image because of its size limit. Update and resubmit to include every source file.",
  },
  bug_report_success_original_failed: {
    zh: "原图保存失败；问题描述和其他诊断信息已提交。",
    en: "The source image could not be saved; the description and other diagnostics were submitted.",
  },
  bug_report_success_close: {
    zh: "完成",
    en: "Done",
  },
  bug_report_validation_description_required: {
    zh: "请填写问题描述",
    en: "Please describe the problem",
  },
  bug_report_validation_contact: {
    zh: "请填写有效的邮箱、QQ 或微信（3 至 320 个字符）。",
    en: "Enter an email address, QQ number, or WeChat ID (3 to 320 characters).",
  },
  bug_report_validation_screenshot_type: {
    zh: "请选择图片文件作为截图。",
    en: "Choose an image file for the screenshot.",
  },
  bug_report_validation_screenshot_read_failed: {
    zh: "读取截图失败，请重试。",
    en: "Could not read the screenshot. Please try again.",
  },
  "settings.category_nav_label": {
    zh: "设置分类",
    en: "Settings categories",
  },
  "settings.category_device": {
    zh: "打印与切片",
    en: "Printer & Slicer",
  },
  "settings.category_device_desc": {
    zh: "默认打印机、喷嘴与切片软件",
    en: "Default printer, nozzle, and slicer",
  },
  "settings.category_general": {
    zh: "常规",
    en: "General",
  },
  "settings.language_label": {
    zh: "界面语言 / Language",
    en: "Language / 界面语言",
  },
  "settings.language_zh": {
    zh: "简体中文",
    en: "简体中文",
  },
  "settings.language_en": {
    zh: "English",
    en: "English",
  },
  "settings.interface_scale_label": {
    zh: "界面缩放",
    en: "Interface scale",
  },
  "settings.interface_scale_description": {
    zh: "界面的排版尺寸固定，不随屏幕分辨率或系统缩放变化：100% 时各种屏幕上的面板占比一致。想更大或更小再逐档调整，也可以按 Ctrl 加号或减号切换，Ctrl 0 回到 100%（Mac 上用 Command 键）。",
    en: "The layout has one fixed size and does not follow the screen resolution or the system scaling: at 100% the panels take the same share of the screen everywhere. Pick a larger or smaller step if you want, or press Ctrl with plus or minus; Ctrl+0 returns to 100% (use Command on a Mac).",
  },
  "settings.interface_scale_failed": {
    zh: "无法读取或更改界面缩放，请重启软件后重试。",
    en: "The interface scale could not be read or changed. Restart the app and try again.",
  },
  "settings.category_general_desc": {
    zh: "通知、导出与界面体验偏好",
    en: "Notifications, exports, and interface preferences",
  },
  "settings.category_conversion": {
    zh: "转换与精度",
    en: "Conversion & Quality",
  },
  "settings.category_conversion_desc": {
    zh: "颜色、SVG 与渐变处理",
    en: "Color, SVG, and gradient handling",
  },
  "settings.category_maintenance": {
    zh: "存储与维护",
    en: "Storage & Maintenance",
  },
  "settings.category_maintenance_desc": {
    zh: "清理临时文件与缓存",
    en: "Clean temporary files and caches",
  },
  "settings.current_device_heading": {
    zh: "当前设备",
    en: "Current Device",
  },
  "settings.current_device_description": {
    zh: "生成 3MF 时默认使用这组切片软件、打印机与喷嘴配置。",
    en: "New 3MF exports use this slicer, printer, and nozzle configuration by default.",
  },
  "settings.change_device": {
    zh: "更改设备",
    en: "Change Device",
  },
  "settings.build_plate_fallback": {
    zh: "之前选择的打印板已不可用，已改用该机型的默认打印板。",
    en: "The previous build plate is no longer available, so this printer's default is selected.",
  },
  "settings.machine_thumbnail_fallback": {
    zh: "设备",
    en: "Device",
  },
  "settings.manual_setup_heading": {
    zh: "手动设置切片软件",
    en: "Manual Slicer Setup",
  },
  "settings.manual_setup_description": {
    zh: "仅在自动检测不到本机切片软件时使用。",
    en: "Use this only when the installed slicer cannot be detected automatically.",
  },
  "settings.witty_loading": {
    zh: "加载趣味消息",
    en: "Loading Witty Messages",
  },
  "settings.witty_loading_desc": {
    zh: "加载过程中显示轻松的提示语。",
    en: "Show lighthearted messages while a task is loading.",
  },
  "settings.header_nav_alignment_heading": {
    zh: "顶部导航对齐",
    en: "Top navigation alignment",
  },
  "settings.header_nav_alignment_description": {
    zh: "选择主导航和子导航的位置。居中：两行导航共用一条中线，空间足够时就是窗口中线；居左：主导航紧跟标题，子导航与主导航第一项左对齐。窗口变窄时会先收起顶部标题文字、只保留标志，给导航腾出空间；标志和右侧按钮之间仍放不下时，主导航才移到下一行。",
    en: "Choose where the main and sub navigation sit. Centered keeps both rows on one shared centre line, which is the middle of the window whenever there is room. Left places the main tabs right after the title and lines the sub tabs up with the first main tab. As the window narrows, the title text is hidden first so only the logo remains; the main tabs move to the next row only when they no longer fit between the logo and the buttons on the right.",
  },
  "settings.header_nav_alignment_label": {
    zh: "对齐方式",
    en: "Alignment",
  },
  "settings.header_nav_alignment_center": {
    zh: "居中",
    en: "Centered",
  },
  "settings.header_nav_alignment_left": {
    zh: "居左",
    en: "Left",
  },
  "settings.preserve_upload_filename_heading": {
    zh: "导出 3MF 时沿用上传文件名",
    en: "Use uploaded filename for 3MF exports",
  },
  "settings.preserve_upload_filename_description": {
    zh: "开启后，普通单件生成会把“海报.png”下载为“海报.3mf”。默认关闭；批量、拼图和大画幅继续使用原有名称。",
    en: "When enabled, a normal single-item export downloads “poster.png” as “poster.3mf”. It is off by default; batch, puzzle, and large-format exports keep their existing names.",
  },
  "settings.generated_file_directory_heading": {
    zh: "生成文件默认保存位置",
    en: "Default save location",
  },
  "settings.generated_file_directory_description": {
    zh: "下载 3MF、导出配方卡等保存对话框会默认打开这个文件夹，仍可在对话框里改选其他位置。",
    en: "Save dialogs for 3MF downloads and recipe exports open in this folder by default; you can still pick another location in the dialog.",
  },
  "settings.generated_file_directory_system_default": {
    zh: "系统默认位置",
    en: "System default",
  },
  "settings.generated_file_directory_choose": {
    zh: "选择文件夹",
    en: "Choose folder",
  },
  "settings.generated_file_directory_reset": {
    zh: "恢复默认",
    en: "Reset",
  },
  "settings.generated_file_directory_pick_failed": {
    zh: "无法打开文件夹选择器，请重试。",
    en: "Could not open the folder picker. Please try again.",
  },
  "settings.cache": {
    zh: "缓存管理",
    en: "Cache Management",
  },
  "settings.clear_cache": {
    zh: "清除缓存",
    en: "Clear Cache",
  },
  "settings.cache_summary": {
    zh: "清除转换过程中产生的临时文件和缓存数据，回收存储空间。",
    en: "Remove temporary files and cached data created during conversion to reclaim storage space.",
  },
  "settings.cache_cleared": {
    zh: "缓存已清除",
    en: "Cache cleared",
  },
  "settings.cache_cleared_detail": {
    zh: "已清除 {count} 个临时文件，释放 {size}",
    en: "Cleared {count} temporary files, freed {size}",
  },
  "settings.cache_clear_failed": {
    zh: "清除缓存失败，请稍后重试",
    en: "Failed to clear cache. Please try again.",
  },
  "settings.completion_notifications_heading": {
    zh: "完成通知",
    en: "Completion notifications",
  },
  "settings.completion_notifications_description": {
    zh: "预览、模型、批量或校准生成完成时发送系统通知；此设置仅保存在当前浏览器。",
    en: "Send a system notification when preview, model, batch, or calibration generation finishes. This setting is stored only in this browser.",
  },
  "settings.completion_notifications_hint": {
    zh: "开启时浏览器会申请通知权限；允许后，完成提醒会显示在 Windows 通知中心或 macOS 通知中心。",
    en: "Enabling this asks the browser for notification permission. Once allowed, completion alerts appear in Windows Notification Center or macOS Notification Center.",
  },
  "settings.completion_notifications_granted": {
    zh: "浏览器已允许通知。开启后，此设备会收到完成提醒。",
    en: "Browser permission is granted. When enabled, this device will receive completion alerts.",
  },
  "settings.completion_notifications_denied": {
    zh: "浏览器已拒绝通知权限，功能保持关闭。请在浏览器的网站通知设置中允许；macOS 还需确认“系统设置 > 通知”未关闭浏览器通知。",
    en: "The browser denied notification permission, so the feature remains off. Allow it in the browser's website notification settings; on macOS, also check that the browser is enabled under System Settings > Notifications.",
  },
  "settings.completion_notifications_default": {
    zh: "尚未授予浏览器通知权限。开启时浏览器会询问；若关闭或忽略提示，功能会保持关闭。",
    en: "Browser notification permission has not been granted. The browser will ask when you enable it; dismissing the prompt keeps the feature off.",
  },
  "settings.completion_notifications_unsupported": {
    zh: "当前浏览器不支持通知，功能保持关闭。",
    en: "This browser does not support notifications, so the feature remains off.",
  },
  "settings.completion_notifications_request_failed": {
    zh: "请求浏览器通知权限失败，功能保持关闭。请稍后重试。",
    en: "The notification permission request failed, so the feature remains off. Please try again later.",
  },
  "settings.solver_cache_density_heading": {
    zh: "颜色计算精度",
    en: "Color calculation quality",
  },
  "settings.solver_cache_density_description": {
    zh: "允许选择更细的颜色搜索网格；精度越高，颜色匹配越细，查找时间也会略有增加。",
    en: "Use a finer color-search grid for tighter matching, with a small increase in lookup time at higher tiers.",
  },
  "settings.solver_cache_density_default_hint": {
    zh: "当前使用标准精度（64³）。",
    en: "Currently using standard quality (64³).",
  },
  "settings.solver_cache_density_select_label": {
    zh: "穷举数量",
    en: "Exhaustive density",
  },
  "settings.solver_cache_density_tip": {
    zh: "构建采用稀疏存储，内存只随实际可达配方数增长（与档位无关），极致档也不会爆内存；查找时间会随档位略有增加，但通常仍是毫秒级。改动后旧缓存不会被覆盖，首次点击「构建」时会产生对应分辨率的新缓存文件。",
    en: "Builds use sparse storage, so memory grows with the number of physically reachable recipes (not with the tier) — even the ultra tiers stay lightweight. Per-lookup time grows mildly with tier but typically stays in the millisecond range. Existing caches are not overwritten — the first build at a new resolution produces a separate cache file.",
  },
  "settings.material_delta_e00_tolerance_heading": {
    zh: "动态叠层颜色容差",
    en: "Dynamic-layer color tolerance",
  },
  "settings.material_delta_e00_tolerance_description": {
    zh: "控制动态材料模式可用多少综合色差换取更短的有效配方。",
    en: "Controls how much color difference dynamic material mode may trade for a shorter effective recipe.",
  },
  "settings.material_delta_e00_tolerance_label": {
    zh: "动态叠层 ΔE00 容差",
    en: "Dynamic-layer ΔE00 tolerance",
  },
  "settings.material_delta_e00_tolerance_hint": {
    zh: "程序先求出范围内的精确 CIEDE2000 最佳值，再选择不超过最佳值加此容差的最短配方。允许范围 0.0–5.0，步进 0.1。",
    en: "The solver first finds the exact CIEDE2000 optimum in range, then chooses the shortest recipe no worse than that optimum plus this tolerance. Allowed range: 0.0–5.0 in 0.1 steps.",
  },
  "settings.svg_pixels_per_mm_heading": {
    zh: "SVG 清晰度",
    en: "SVG clarity",
  },
  "settings.svg_pixels_per_mm_label": {
    zh: "采样密度",
    en: "Sampling density",
  },
  "settings.svg_pixels_per_mm_tip": {
    zh: "仅在“高保真”模式处理 SVG 图片时生效；数值越大边缘越细，处理时间和内存占用也会增加。允许范围 2.0–50.0，步进 0.1。",
    en: "Only affects SVG images processed in High-Fidelity mode. Higher values preserve finer edges but increase processing time and memory use. Allowed range: 2.0–50.0 in 0.1 steps.",
  },
  "settings.svg_pixels_per_mm_reset": {
    zh: "恢复默认",
    en: "Reset default",
  },
  "settings.svg_pixels_per_mm_default_hint": {
    zh: "默认值为 10.0 像素/毫米。",
    en: "The default is 10.0 px/mm.",
  },
  "settings.smooth_vector_preview_heading": {
    zh: "平滑 SVG 轻量预览",
    en: "Smooth lightweight SVG preview",
  },
  "settings.smooth_vector_preview_description": {
    zh: "优先用 SVG 原始轮廓生成平滑、轻量的浏览器 3D 模型；关闭后回退旧版像素分区预览。",
    en: "Prefer smooth, lightweight browser 3D geometry from the original SVG outlines; turn it off to use the legacy pixel-segmented preview.",
  },
  "settings.smooth_vector_preview_hint": {
    zh: "默认开启，仅影响原生矢量模式的浏览器 3D 显示，不改变 3MF、材料或打印质量。可在兼容性排查时临时关闭。",
    en: "On by default. This affects only browser 3D display for native Vector mode; it does not change the 3MF, materials, or print quality. Turn it off temporarily for compatibility troubleshooting.",
  },
  "settings.smooth_vector_preview_help_aria": {
    zh: "关于平滑 SVG 轻量预览",
    en: "About smooth lightweight SVG preview",
  },
  "settings.auto_replace_gradient_tip": {
    zh: "开启后，预览会等待颜色合并完成。关闭不会撤销已有合并；可在颜色工作站撤销，或关闭后重新导入原图。",
    en: "Preview waits for color merging to finish. Turning this off does not undo existing merges; undo them in the Color Workstation or re-import the original image after disabling it.",
  },
  "settings.printer_options_load_failed": {
    zh: "打印机列表加载失败：{error}",
    en: "Failed to load printer options: {error}",
  },
  "settings.slicer_options_load_failed": {
    zh: "切片器列表加载失败：{error}",
    en: "Failed to load slicer options: {error}",
  },
  "settings.template_title": {
    zh: "3MF 项目模板",
    en: "3MF project template",
  },
  "settings.template_builtin": {
    zh: "使用内置配置",
    en: "Use built-in settings",
  },
  "settings.template_summary": {
    zh: "导入当前切片软件保存的单盘 3MF 项目，沿用其中的耗材和全局工艺设置。模板须与所选打印机、喷嘴和切片软件匹配；不匹配时会报错。",
    en: "Import a single-plate 3MF saved by the selected slicer to reuse its material and global process settings. The template must match the selected printer, nozzle and slicer; mismatches produce an error.",
  },
  "settings.template_hint": {
    zh: "保留模板的速度、加速度、温度、流量、回抽和冷却设置。模型使用模板耗材槽位，槽位数量按生成流程保留或收紧。Lumina 按模型需要覆盖层高、线宽、墙层、顶底壳层和填充率；擦料塔按下方自动摆放选项处理。原模型、局部参数和修改器不导入。",
    en: "Keeps the template's speed, acceleration, temperature, flow, retraction and cooling settings. The model uses template material slots; the workflow retains or compacts the slot table. Lumina overrides layer height, line width, walls, shells and infill as required by the model. Tower handling follows the automatic placement option below. Source geometry, local settings and modifiers are not imported.",
  },
  "settings.template_excluded": {
    zh: "支持图像、矢量、材料档案、大幅分块和模型覆面导出。批量、拼图、校准和色块生成请先选择内置配置。",
    en: "Supports image, vector, material-archive, large-format and model-surface exports. Select built-in settings for batch, puzzle, calibration and swatch generation.",
  },
  "settings.template_active_scope_hint": {
    zh: "当前已选自定义模板；批量、拼图、校准和色块生成需先切回内置配置。",
    en: "A custom template is selected. Switch to built-in settings before batch, puzzle, calibration or swatch generation.",
  },
  "settings.template_missing_option": {
    zh: "所选模板在本机不可用",
    en: "Selected template unavailable on this device",
  },
  "settings.template_missing": {
    zh: "模板仅保存在本机，分享配方不会携带模板文件。请在本机导入原项目并重新选择，或切回内置配置；生成时不会静默替换模板。",
    en: "Templates are stored locally; shared recipes do not contain the template file. Import the source project on this device and select it again, or choose built-in settings. Generation will not silently replace the template.",
  },
  "settings.template_name": {
    zh: "模板名称（可选）",
    en: "Template name (optional)",
  },
  "settings.template_file": {
    zh: "3MF 项目文件",
    en: "3MF project file",
  },
  "settings.template_choose_file": {
    zh: "选择 3MF 文件",
    en: "Choose 3MF file",
  },
  "settings.template_change_file": {
    zh: "重新选择文件",
    en: "Choose another file",
  },
  "settings.template_metadata": {
    zh: "{printer} · {slicer} · {nozzle} mm · {count} 个耗材槽位",
    en: "{printer} · {slicer} · {nozzle} mm · {count} material slots",
  },
  "settings.template_import": {
    zh: "导入模板",
    en: "Import template",
  },
  "settings.template_delete": {
    zh: "删除模板",
    en: "Delete template",
  },
  "settings.template_load_error": {
    zh: "无法加载模板，请重新打开设置重试。",
    en: "Could not load templates. Reopen Settings to retry.",
  },
  "settings.template_file_error": {
    zh: "请选择 .3mf 项目文件。",
    en: "Choose a .3mf project file.",
  },
  "settings.template_import_error": {
    zh: "模板导入失败：",
    en: "Template import failed:",
  },
  "settings.template_delete_error": {
    zh: "模板删除失败，请重试：",
    en: "Could not delete the template. Retry:",
  },
  "settings.base_layer_height_modifier": {
    zh: "底板层高修改器",
    en: "Base-plate layer-height modifier",
  },
  "settings.base_layer_height_modifier_desc": {
    zh: "生成 3MF 时会计入固定首层，并选择能准确落在底板边界、且符合当前机型限制的较粗层高，缩短底板耗时并避免余数导致少层。仅对当前设置中选择的兼容切片软件生效，并使用各自的机器配置；浮雕、双面模型或没有安全可选值时会自动跳过。",
    en: "When generating a 3MF, this accounts for the fixed first layer and selects a compatible coarser height that lands exactly on the backing boundary and fits the selected printer. It applies only to the compatible slicer selected in Settings and uses that slicer's own machine profile; reliefs, double-sided prints, and cases where no safe value exists are skipped.",
  },
  "settings.wipe_tower_auto_placement": {
    zh: "擦料塔自动摆放",
    en: "Automatic wipe-tower placement",
  },
  "settings.wipe_tower_auto_placement_desc": {
    zh: "生成 3MF 时，Lumina 会根据所选打印机的可打印区域自动移动模型，并调整擦料塔的位置和尺寸来避免碰撞。关闭后会保留切片软件模板里的擦料塔参数，需要你在切片软件中自行检查和调整。",
    en: "When generating a 3MF, Lumina uses the selected printer's build area to move the model and adjust the wipe tower's position and size to avoid collisions. Turn this off to keep the slicer template's tower settings and check the layout manually in your slicer.",
  },
  "settings.prusa_preview_help": {
    zh: "Prusa 工程使用上方所示版本的预览格式。多色导出需要 MMU 或足够的打印头；内置配置使用原生默认的 0.4 mm 喷嘴。",
    en: "Prusa projects use the preview format of the version shown above. Multicolor exports need an MMU or enough print heads. Bundled profiles use the native default 0.4 mm nozzle.",
  },
  "settings.custom_slicer_path_help": {
    zh: "macOS 可粘贴 .app 路径，例如 /Applications/Bambu Studio.app；保存后会优先用于打开 3MF。",
    en: "On macOS, paste a .app path such as /Applications/Bambu Studio.app. Saved paths are preferred when opening 3MF files.",
  },
  "settings.custom_slicer_path_placeholder": {
    zh: "/Applications/Bambu Studio.app",
    en: "/Applications/Bambu Studio.app",
  },
  "settings.custom_slicer_save": {
    zh: "校验并保存",
    en: "Validate & Save",
  },
  "settings.custom_slicer_clear": {
    zh: "清除",
    en: "Clear",
  },
  "vec.title": {
    zh: "图像转矢量",
    en: "Image Vectorizer",
  },
  "vec.upload_hint": {
    zh: "拖放或点击上传图片进行矢量化",
    en: "Drag & drop or click to upload an image for vectorization",
  },
  "vec.basic_params": {
    zh: "基础参数",
    en: "Basic Parameters",
  },
  "vec.advanced_params": {
    zh: "高级参数",
    en: "Advanced Parameters",
  },
  "vec.output_enhance": {
    zh: "输出增强",
    en: "Output Enhancement",
  },
  "vec.num_colors": {
    zh: "颜色数量",
    en: "Number of Colors",
  },
  "vec.num_colors_auto": {
    zh: "自动",
    en: "Auto",
  },
  "vec.num_colors_manual": {
    zh: "手动",
    en: "Manual",
  },
  "vec.detail_level": {
    zh: "细节等级",
    en: "Detail Level",
  },
  "vec.detail_level_on": {
    zh: "启用",
    en: "On",
  },
  "vec.detail_level_off": {
    zh: "禁用",
    en: "Off",
  },
  "vec.smoothness": {
    zh: "平滑度",
    en: "Smoothness",
  },
  "vec.svg_enable_stroke": {
    zh: "启用描边",
    en: "Enable Stroke",
  },
  "vec.svg_stroke_width": {
    zh: "描边宽度",
    en: "Stroke Width",
  },
  "vec.thin_line_max_radius": {
    zh: "薄线检测半径",
    en: "Thin Line Max Radius",
  },
  "vec.enable_coverage_fix": {
    zh: "启用覆盖修复",
    en: "Enable Coverage Fix",
  },
  "vec.min_coverage_ratio": {
    zh: "最小覆盖率",
    en: "Min Coverage Ratio",
  },
  "vec.adv_preprocess": {
    zh: "预处理",
    en: "Preprocessing",
  },
  "vec.smoothing_spatial": {
    zh: "空间平滑半径",
    en: "Spatial Smoothing",
  },
  "vec.smoothing_color": {
    zh: "颜色平滑半径",
    en: "Color Smoothing",
  },
  "vec.max_working_pixels": {
    zh: "最大工作像素数",
    en: "Max Working Pixels",
  },
  "vec.adv_segmentation": {
    zh: "超像素分割",
    en: "Superpixel Segmentation",
  },
  "vec.slic_region_size": {
    zh: "超像素区域大小",
    en: "SLIC Region Size",
  },
  "vec.edge_sensitivity": {
    zh: "边缘敏感度",
    en: "Edge Sensitivity",
  },
  "vec.refine_passes": {
    zh: "边界细化次数",
    en: "Refine Passes",
  },
  "vec.enable_antialias_detect": {
    zh: "启用抗锯齿检测",
    en: "Antialiasing Detection",
  },
  "vec.aa_tolerance": {
    zh: "抗锯齿容差",
    en: "AA Tolerance",
  },
  "vec.adv_curve_fitting": {
    zh: "曲线拟合",
    en: "Curve Fitting",
  },
  "vec.curve_fit_error": {
    zh: "曲线拟合误差",
    en: "Curve Fit Error",
  },
  "vec.contour_simplify": {
    zh: "轮廓简化强度",
    en: "Contour Simplification",
  },
  "vec.merge_segment_tolerance": {
    zh: "线段合并容差",
    en: "Merge Segment Tolerance",
  },
  "vec.adv_filtering": {
    zh: "区域过滤",
    en: "Region Filtering",
  },
  "vec.min_region_area": {
    zh: "最小区域面积",
    en: "Min Region Area",
  },
  "vec.max_merge_color_dist": {
    zh: "最大合并色差",
    en: "Max Merge Color Dist",
  },
  "vec.min_contour_area": {
    zh: "最小轮廓面积",
    en: "Min Contour Area",
  },
  "vec.min_hole_area": {
    zh: "最小孔洞面积",
    en: "Min Hole Area",
  },
  "vec.submit": {
    zh: "开始矢量化",
    en: "Start Vectorization",
  },
  "vec.processing": {
    zh: "正在矢量化...",
    en: "Vectorizing...",
  },
  "vec.result_title": {
    zh: "矢量化结果",
    en: "Vectorization Result",
  },
  "vec.original": {
    zh: "原始图片",
    en: "Original",
  },
  "vec.svg_preview": {
    zh: "SVG 预览",
    en: "SVG Preview",
  },
  "vec.compare_slider": {
    zh: "对比预览中的原图占比",
    en: "Original image percentage",
  },
  "vec.shapes": {
    zh: "形状数",
    en: "Shapes",
  },
  "vec.colors": {
    zh: "颜色数",
    en: "Colors",
  },
  "vec.download_svg": {
    zh: "下载 SVG",
    en: "Download SVG",
  },
  "vec.send_to_converter": {
    zh: "发送到图像转换",
    en: "Send to Image Converter",
  },
  "vec.resource_action_failed": {
    zh: "SVG 文件暂时无法读取，请重新生成后再试。",
    en: "The SVG file could not be read. Regenerate it and try again.",
  },
  "vec.error": {
    zh: "矢量化失败",
    en: "Vectorization Failed",
  },
  "vec.hint_num_colors": {
    zh: "自动模式会检测图像的最优颜色数量。切换到手动模式可指定固定值（2-256）。",
    en: "Auto mode detects the optimal color count. Switch to Manual to specify a fixed value (2-256).",
  },
  "vec.hint_smoothness": {
    zh: "整体轮廓平滑度。0 = 保留所有细节；1 = 最大平滑。控制抽稀精度和平滑迭代。",
    en: "Overall contour smoothness. 0 = preserve all details; 1 = maximum smoothing. Controls decimation precision and smoothing iterations.",
  },
  "vec.hint_detail_level": {
    zh: "统一细节控制。启用后用一个滑块同时调整多个细节参数；禁用时使用各项独立参数。",
    en: "Unified detail control. When enabled, a single slider adjusts multiple detail parameters; when disabled, individual parameters are used.",
  },
  "vec.hint_svg_enable_stroke": {
    zh: "为 SVG 路径添加描边。可以减少色块之间的接缝（白线）。",
    en: "Add stroke to SVG paths. Helps reduce visible seams (white gaps) between color regions.",
  },
  "vec.hint_svg_stroke_width": {
    zh: "描边线条的宽度。增大可更好覆盖接缝，但可能导致细节丢失。",
    en: "Width of the stroke lines. Larger values cover seams better but may blur fine details.",
  },
  "vec.hint_thin_line_max_radius": {
    zh: "薄线检测的最大半径。用于检测并保留图像中的细线结构。",
    en: "Max radius for thin line detection. Used to detect and preserve thin structures in the image.",
  },
  "vec.hint_enable_coverage_fix": {
    zh: "启用后会扩展区域边界以确保完整覆盖画布，消除微小间隙。",
    en: "Expands region boundaries to ensure full canvas coverage, eliminating tiny gaps.",
  },
  "vec.hint_min_coverage_ratio": {
    zh: "画布最小覆盖率阈值。低于此值时会触发覆盖修复。通常保持接近 1.0。",
    en: "Minimum canvas coverage ratio threshold. Coverage fix is triggered below this value. Keep close to 1.0.",
  },
  "vec.hint_smoothing_spatial": {
    zh: "Mean Shift 空间半径。增大可降噪，但可能模糊细小结构。",
    en: "Mean Shift spatial radius. Larger values reduce noise but may blur fine structures.",
  },
  "vec.hint_smoothing_color": {
    zh: "Mean Shift 颜色半径。增大可合并相近颜色，减少颜色碎片。",
    en: "Mean Shift color radius. Larger values merge similar colors, reducing color fragmentation.",
  },
  "vec.hint_max_working_pixels": {
    zh: "内部处理的最大像素数。大图会被缩小到此限制以提升速度。增大可保留更多细节但更慢。",
    en: "Max pixels for internal processing. Large images are downscaled to this limit for speed. Increase to preserve more detail at the cost of speed.",
  },
  "vec.hint_slic_region_size": {
    zh: "超像素初始区域大小。小值产生更多超像素，保留更多细节但更慢。",
    en: "Initial superpixel region size. Smaller values create more superpixels with more detail but slower processing.",
  },
  "vec.hint_edge_sensitivity": {
    zh: "边缘检测敏感度。高值更积极地保留边缘，低值产生更平滑的分割。",
    en: "Edge detection sensitivity. Higher values preserve edges more aggressively; lower values produce smoother segmentation.",
  },
  "vec.hint_refine_passes": {
    zh: "边界细化迭代次数。更多次迭代产生更精确的区域边界，但增加处理时间。",
    en: "Boundary refinement iterations. More passes produce more precise region boundaries at the cost of processing time.",
  },
  "vec.hint_enable_antialias_detect": {
    zh: "检测并处理抗锯齿像素。对带有平滑边缘的图像效果好，但可能影响像素画风格图像。",
    en: "Detect and handle antialiased pixels. Works well for images with smooth edges but may affect pixel art style images.",
  },
  "vec.hint_aa_tolerance": {
    zh: "抗锯齿检测的颜色容差（LAB ΔE）。增大可检测更多抗锯齿像素。",
    en: "Color tolerance for antialiasing detection (LAB ΔE). Increase to detect more antialiased pixels.",
  },
  "vec.hint_curve_fit_error": {
    zh: "贝塞尔曲线拟合的最大误差（像素）。小值更精确但产生更多锚点；大值更平滑但可能丢失细节。",
    en: "Max error for Bezier curve fitting (pixels). Smaller values are more precise with more anchor points; larger values are smoother but may lose detail.",
  },
  "vec.hint_contour_simplify": {
    zh: "轮廓简化强度。增大可减少轮廓点数，使路径更简洁。",
    en: "Contour simplification strength. Increase to reduce contour points for cleaner paths.",
  },
  "vec.hint_merge_segment_tolerance": {
    zh: "共线线段合并容差。增大可合并更多近似共线的线段。",
    en: "Tolerance for merging collinear segments. Increase to merge more nearly-collinear segments.",
  },
  "vec.hint_min_region_area": {
    zh: "面积小于此值的区域会被合并到相邻区域。增大可减少小碎片。",
    en: "Regions smaller than this area are merged into neighbors. Increase to reduce small fragments.",
  },
  "vec.hint_max_merge_color_dist": {
    zh: "区域合并时允许的最大色差（LAB ΔE²）。增大可合并颜色差异更大的相邻区域。",
    en: "Max color distance for region merging (LAB ΔE²). Increase to merge neighbors with larger color differences.",
  },
  "vec.hint_min_contour_area": {
    zh: "面积小于此值的轮廓会被过滤掉。用于去除微小噪点形状。",
    en: "Contours smaller than this area are filtered out. Used to remove tiny noise shapes.",
  },
  "vec.hint_min_hole_area": {
    zh: "面积小于此值的孔洞会被填充。用于去除区域内的微小空洞。",
    en: "Holes smaller than this area are filled in. Used to remove tiny voids inside regions.",
  },
  common_unit_px_per_mm: {
    zh: "像素/毫米",
    en: "px/mm",
  },
  tutorial_welcome_title: {
    zh: "欢迎使用 Lumina Studio",
    en: "Welcome to Lumina Studio",
  },
  tutorial_welcome_body: {
    zh: "Lumina Studio 可以把一张普通图片转换成多色 3D 打印文件（3MF）：用几种耗材一层层叠着打印，叠出丰富的颜色。\n\n这份新手引导按第一次打印的顺序，带你一步步设置好打印机、耗材和参数，大约需要 3 分钟。",
    en: "Lumina Studio turns an ordinary picture into a multi-color 3D print file (3MF) by stacking a few materials layer by layer to mix rich colors.\n\nThis tour follows the order of a first print and walks you through setting up your printer, materials and settings. It takes about 3 minutes.",
  },
  tutorial_welcome_note: {
    zh: "每一步都可以直接在高亮区域里完成设置，也可以只看说明、点「下一步」继续。之后可以随时打开右上角的菜单（三条横线图标），选择“新手引导”重新查看。",
    en: "You can set things up right in the highlighted area at each step, or just read and click Next. You can reopen the tour any time from the menu in the top-right corner (the three-line icon).",
  },
  tutorial_welcome_start: {
    zh: "开始引导",
    en: "Start tour",
  },
  tutorial_welcome_skip: {
    zh: "跳过",
    en: "Skip",
  },
  tutorial_welcome_close: {
    zh: "关闭并跳过引导",
    en: "Close and skip the tour",
  },
  tutorial_progress_label: {
    zh: "新手引导",
    en: "Beginner tour",
  },
  tutorial_back: {
    zh: "上一步",
    en: "Back",
  },
  tutorial_next: {
    zh: "下一步",
    en: "Next",
  },
  tutorial_next_countdown: {
    zh: "下一步 ({seconds}s)",
    en: "Next ({seconds}s)",
  },
  tutorial_done: {
    zh: "完成",
    en: "Done",
  },
  tutorial_done_countdown: {
    zh: "完成 ({seconds}s)",
    en: "Done ({seconds}s)",
  },
  tutorial_flow_label: {
    zh: "操作步骤",
    en: "Steps",
  },
  tutorial_need_label: {
    zh: "需要准备：",
    en: "What you need: ",
  },
  tutorial_fit_label: {
    zh: "适合：",
    en: "Best for: ",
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
  tutorial_interactive_hint: {
    zh: "可以直接在高亮区域里设置。",
    en: "You can set this up right in the highlighted area.",
  },
  tutorial_interactive_auto_hint: {
    zh: "可以直接在高亮区域里操作，完成后会自动进入下一步。",
    en: "You can do this right in the highlighted area; the tour moves on when you are done.",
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
  tutorial_controls_label: {
    zh: "鼠标操作",
    en: "Mouse controls",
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
};
