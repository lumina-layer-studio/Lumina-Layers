import type { TranslationEntry } from "../translations";

export const calibrationTranslations: Record<string, TranslationEntry> = {
  material_guide_next_extract: { zh: "拍好照片后去提取", en: "Next: Extract from photo" },
  material_guide_name_placeholder: { zh: "系列、颜色或色号（可稍后补充）", en: "Series, color, or code (optional)" },
  lut_profile_guide_title: {
    zh: "推荐优先使用耗材档案",
    en: "Material Profiles Recommended First",
  },
  lut_profile_guide_body: {
    zh: "想制作手头耗材的色彩数据，建议优先使用耗材档案：先去耗材库找现成档案，没有同款时只需按单卷耗材打印小张黑白梯度卡，省时省料、成功率高，以后换一卷料也不用整套重打。全量 LUT 校准板耗时长、拍照容错较低，更适合维护已有经典 LUT 配方时使用。",
    en: "To build color data for filaments on hand, start with Material Profiles: check the material library for ready-made profiles first, or print a small black-and-white gradient card per spool if no match exists. It saves time and filament with a higher success rate, and swapping a single spool later does not require reprinting the whole set. Full LUT calibration boards take longer and are more sensitive to photo conditions, so they are best reserved for maintaining existing classic LUT recipes.",
  },
  lut_profile_guide_compact_body: {
    zh: "首次自建耗材色彩数据，推荐优先用耗材档案或单卷梯度卡，省时省料、成功率更高。",
    en: "For new filament color data, start with Material Profiles or a single-spool gradient card for faster, more reliable results.",
  },
  lut_profile_guide_open_library: {
    zh: "去耗材库找现成档案",
    en: "Browse Material Library",
  },
  lut_profile_guide_open_gradient: {
    zh: "去打印单卷梯度卡",
    en: "Print Gradient Card",
  },
  lut_profile_guide_dismiss: {
    zh: "不再提示",
    en: "Don't show again",
  },
  cal_desc: {
    zh: "生成1024种颜色的校准板，打印后用于提取打印机的实际色彩数据。",
    en: "Generate a 1024-color calibration board to extract your printer's actual color data.",
  },
  cal_params: {
    zh: "参数",
    en: "Parameters",
  },
  cal_color_mode: {
    zh: "色彩模式",
    en: "Color Mode",
  },
  cal_block_size: {
    zh: "色块尺寸 (mm)",
    en: "Block Size (mm)",
  },
  cal_gap: {
    zh: "间隙 (mm)",
    en: "Gap (mm)",
  },
  cal_generate_btn: {
    zh: "生成",
    en: "Generate",
  },
  cal_status: {
    zh: "状态",
    en: "Status",
  },
  cal_preview: {
    zh: "预览",
    en: "Preview",
  },
  cal_download_zip: { zh: "下载压缩包", en: "Download ZIP" },
  cal_ready_bw: {
    zh: "黑白校准板已生成（8 × 8，含边框）。颜色为白、黑。",
    en: "Black and white calibration board ready (8 × 8 including the border). Colors: white and black.",
  },
  cal_ready_rybw: {
    zh: "校准板已生成，白、红、黄、蓝四种颜色已组合为一个对象。",
    en: "Calibration board ready. White, red, yellow and blue are grouped as one object.",
  },
  cal_ready_cmyw: {
    zh: "校准板已生成，白、青、品红、黄四种颜色已组合为一个对象。",
    en: "Calibration board ready. White, cyan, magenta and yellow are grouped as one object.",
  },
  cal_ready_cmywgk: {
    zh: "6 色校准板已生成（38 × 38，含边框）。颜色为白、青、品红、绿、黄、黑。",
    en: "6-color calibration board ready (38 × 38 including the border). Colors: white, cyan, magenta, green, yellow and black.",
  },
  cal_ready_rybwgk: {
    zh: "6 色校准板已生成（38 × 38，含边框）。颜色为白、红、黄、蓝、绿、黑。",
    en: "6-color calibration board ready (38 × 38 including the border). Colors: white, red, yellow, blue, green and black.",
  },
  cal_ready_width: { zh: "板宽 {width} 毫米。", en: " Board width: {width} mm." },
  cal_ready_5_ext: {
    zh: "5 色扩展校准套件已生成（第 1、2 页）。",
    en: "Extended 5-color calibration kit ready (pages 1 and 2).",
  },
  cal_ready_8: {
    zh: "8 色校准套件已生成（第 1、2 页及数据清单）。",
    en: "8-color calibration kit ready (pages 1 and 2 and the data manifest).",
  },
  cal_ready_8_full: {
    zh: "8 色完整校准套件已生成（含全部页面及数据清单）。",
    en: "Full 8-color calibration kit ready (all pages and the data manifest).",
  },
  mat_gradient_kit_ready: {
    zh: "梯度卡已生成，打印文件已打包。",
    en: "Gradient card ready. The print file is in the ZIP archive.",
  },
  ext_rotate_btn: {
    zh: "↺ 旋转",
    en: "↺ Rotate",
  },
  ext_correction_section: {
    zh: "校正参数",
    en: "Correction",
  },
  ext_nudge_section: {
    zh: "角点位置微调",
    en: "Corner Fine-Tune",
  },
  ext_nudge_step_label: {
    zh: "微调步长 (像素)",
    en: "Step (px)",
  },
  ext_nudge_step_hint: {
    zh: "每次点击方向按钮时角点移动的像素数量。值越大移动越快，值越小移动越精细。",
    en: "Number of pixels each directional button press moves the corner. Larger values move faster, smaller values allow finer adjustment.",
  },
  ext_nudge_active_corner_label: {
    zh: "当前调整角点",
    en: "Active Corner",
  },
  ext_nudge_hint_empty: {
    zh: "请先在画布上放置角点",
    en: "Place corners on the canvas first",
  },
  ext_nudge_up: {
    zh: "上移",
    en: "Up",
  },
  ext_nudge_down: {
    zh: "下移",
    en: "Down",
  },
  ext_nudge_left: {
    zh: "左移",
    en: "Left",
  },
  ext_nudge_right: {
    zh: "右移",
    en: "Right",
  },
  ext_nudge_keyboard_hint: {
    zh: "提示：可使用键盘方向键进行微调",
    en: "Tip: arrow keys also nudge the active corner",
  },
  ext_corner_pos_tl: { zh: "左上", en: "Top-Left" },
  ext_corner_pos_tr: { zh: "右上", en: "Top-Right" },
  ext_corner_pos_br: { zh: "右下", en: "Bottom-Right" },
  ext_corner_pos_bl: { zh: "左下", en: "Bottom-Left" },
  ext_color_white: { zh: "白色", en: "White" },
  ext_color_black: { zh: "黑色", en: "Black" },
  ext_color_cyan: { zh: "青色", en: "Cyan" },
  ext_color_magenta: { zh: "品红", en: "Magenta" },
  ext_color_yellow: { zh: "黄色", en: "Yellow" },
  ext_color_red: { zh: "红色", en: "Red" },
  ext_color_blue: { zh: "蓝色", en: "Blue" },
  ext_vignette: {
    zh: "暗角校正",
    en: "Vignette",
  },
  ext_zoom: {
    zh: "缩放",
    en: "Zoom",
  },
  ext_distortion: {
    zh: "畸变",
    en: "Distortion",
  },
  ext_offset_x: {
    zh: "X偏移",
    en: "Offset X",
  },
  ext_offset_y: {
    zh: "Y偏移",
    en: "Offset Y",
  },
  cal_color_mode_label: {
    zh: "颜色模式",
    en: "Color Mode",
  },
  cal_color_mode_hint: {
    zh: "选择要生成的校准板颜色模式。",
    en: "Select the color mode for the calibration board.",
  },
  cal_block_size_label: {
    zh: "色块尺寸",
    en: "Block Size",
  },
  cal_block_size_hint: {
    zh: "定义单个色块的边长（毫米）。推荐值: 5.00mm。",
    en: "Define the edge length of a single block (in mm). Recommended: 5.00mm.",
  },
  cal_gap_label: {
    zh: "色块间距",
    en: "Block Gap",
  },
  cal_gap_hint: {
    zh: "定义相邻色块之间的间隙（毫米）。推荐值: 0.84mm。",
    en: "Define the gap between adjacent blocks (in mm). Recommended: 0.84mm.",
  },
  cal_backing_thickness_label: {
    zh: "底板厚度",
    en: "Backing Thickness",
  },
  cal_backing_thickness_hint: {
    zh: "调整底板层的物理厚度（毫米）。每一格对应一层打印层（0.08 mm），推荐值: 1.20 mm。",
    en: "Adjust the backing layer thickness in millimeters. Each tick equals one print layer (0.08 mm); recommended: 1.20 mm.",
  },
  cal_8color_full_export_label: {
    zh: "导出全部 8 色配方",
    en: "Export Full 8-Color Recipes",
  },
  cal_8color_full_export_hint: {
    zh: "生成多页 ZIP，每页包含 3MF 和对应配方 JSON，不影响现有两页提取流程。",
    en: "Generate a multi-page ZIP with a 3MF and matching recipe JSON for each page without changing the existing two-page extraction flow.",
  },
  cal_8color_full_export_on: {
    zh: "全量",
    en: "Full",
  },
  cal_8color_full_export_off: {
    zh: "精简",
    en: "Compact",
  },
  cal_preview_alt: {
    zh: "校准板预览",
    en: "Calibration preview",
  },
  ext_color_mode_label: {
    zh: "颜色模式",
    en: "Color Mode",
  },
  ext_color_mode_hint: {
    zh: "选择与您打印的校准板对应的颜色模式。不同的模式会决定提取颜色时使用的色块数量和布局。",
    en: "Select the color mode corresponding to your printed calibration board. This determines the number and layout of color blocks extracted.",
  },
  ext_page_label: {
    zh: "校准板页码",
    en: "Board Page",
  },
  ext_page_hint: {
    zh: "选择当前上传照片对应的校准板页码。部分颜色模式（如 8色 或 5色扩展）由多张校准板组成。",
    en: "Select the page number for the current photo. Some color modes (like 8-Color or 5-Color Extended) span multiple boards.",
  },
  ext_page_number_prefix: {
    zh: "",
    en: "Page ",
  },
  ext_page_number_suffix: {
    zh: "号",
    en: "",
  },
  ext_upload_label: {
    zh: "上传校准板照片",
    en: "Upload Calibration Board Photo",
  },
  ext_offset_x_label: {
    zh: "水平偏移 (offset_x)",
    en: "Horizontal Offset (offset_x)",
  },
  ext_offset_x_hint: {
    zh: "水平方向位移校正。向右偏移为正，向左为负，单位为像素。",
    en: "Horizontal displacement correction. Positive moves right, negative moves left, in pixels.",
  },
  ext_offset_y_label: {
    zh: "垂直偏移 (offset_y)",
    en: "Vertical Offset (offset_y)",
  },
  ext_offset_y_hint: {
    zh: "垂直方向位移校正。向下偏移为正，向上为负，单位为像素。",
    en: "Vertical displacement correction. Positive moves down, negative moves up, in pixels.",
  },
  ext_zoom_label: {
    zh: "缩放 (zoom)",
    en: "Zoom",
  },
  ext_zoom_hint: {
    zh: "对检测到的棋盘格进行缩放校正。1.0 表示原始尺寸，小于 1 则缩小，大于 1 则放大。",
    en: "Scale correction for the detected checkerboard. 1.0 means original size; less than 1 shrinks, greater than 1 enlarges.",
  },
  ext_distortion_label: {
    zh: "畸变校正 (distortion)",
    en: "Distortion Correction",
  },
  ext_distortion_hint: {
    zh: "桶形/枕形畸变校正系数。正值矫正桶形畸变，负值矫正枕形畸变，0 表示不校正。",
    en: "Barrel/pincushion distortion correction coefficient. Positive corrects barrel distortion, negative corrects pincushion, zero disables correction.",
  },
  ext_vignette_label: {
    zh: "暗角校正",
    en: "Vignette Correction",
  },
  ext_vignette_hint: {
    zh: "自动检测并补偿镜头暗角导致的边缘亮度下降，使颜色提取更均匀准确。",
    en: "Automatically detects and compensates for edge brightness falloff caused by lens vignetting for more uniform and accurate color extraction.",
  },
  ext_auto_wb_label: {
    zh: "自动白平衡",
    en: "Auto White Balance",
  },
  ext_auto_wb_hint: {
    zh: "自动校正图像的白平衡，将白色参考块还原为标准白色，使整体色彩更准确。",
    en: "Automatically corrects the image white balance, restoring the white reference patch to standard white for more accurate overall colors.",
  },
  ext_colorchecker_label: {
    zh: "ColorChecker 校色",
    en: "ColorChecker Calibration",
  },
  ext_colorchecker_hint: {
    zh: "启用后将使用图片中的 ColorChecker 色卡计算颜色校正矩阵 (CCM)，先校正图片颜色再进行提取，适用于照片色温偏差较大的场景。",
    en: "When enabled, computes a Color Correction Matrix (CCM) from the ColorChecker card in the image, applying color correction before extraction. Useful when photos have significant color temperature deviation.",
  },
  ext_cc_step1_title: {
    zh: "第 1 步：标记 ColorChecker 色卡",
    en: "Step 1: Mark ColorChecker Card",
  },
  ext_cc_step1_hint: {
    zh: "请在图片上点击 ColorChecker 色卡的 4 个角点",
    en: "Click the 4 corners of the ColorChecker card in the image",
  },
  ext_cc_warp_btn: {
    zh: "生成预览",
    en: "Generate Preview",
  },
  ext_cc_calibrate_btn: {
    zh: "执行校色",
    en: "Calibrate",
  },
  ext_cc_step_review_title: {
    zh: "检查采样点",
    en: "Review Patch Points",
  },
  ext_cc_step_review_hint: {
    zh: "下方为校色卡透视展开预览，标注了 24 个采样点。如有偏差，先选择编号再在图上点击新的位置来修正；确认无误后点击「执行校色」。",
    en: "Below is the warped ColorChecker preview with 24 sampling points. To adjust, select a patch number then click its correct position on the image. When satisfied, click Calibrate.",
  },
  ext_cc_dialog_title: {
    zh: "ColorChecker 色卡校色",
    en: "ColorChecker Calibration",
  },
  ext_cc_open_dialog_btn: {
    zh: "打开校色工具",
    en: "Open Calibration Tool",
  },
  ext_cc_recalibrate_btn: {
    zh: "重新校色 / 替换",
    en: "Recalibrate / Replace",
  },
  ext_cc_auto_detect_btn: {
    zh: "自动定位色卡",
    en: "Auto Locate Card",
  },
  ext_cc_auto_detect_success: {
    zh: "已自动定位色卡",
    en: "Card auto-located",
  },
  ext_cc_auto_detect_failed: {
    zh: "自动定位失败，请手动点选四角",
    en: "Auto locate failed. Mark the four corners manually.",
  },
  ext_cc_corner_adjust_hint: {
    zh: "按顺序点选四角；点完后可拖动圆点，或先选中角点再在图片上点击新位置。",
    en: "Mark the four corners in order. After that, drag a handle or select a corner and click a new position.",
  },
  ext_cc_corner_label: {
    zh: "色卡角点",
    en: "Card corner",
  },
  ext_cc_patch_orientation_label: {
    zh: "色块方向",
    en: "Patch Order",
  },
  ext_cc_patch_orientation_normal: {
    zh: "正常",
    en: "Normal",
  },
  ext_cc_patch_orientation_rotate_180: {
    zh: "旋转 180°",
    en: "Rotated 180°",
  },
  ext_cc_patch_orientation_flip_horizontal: {
    zh: "水平镜像",
    en: "Mirrored Horizontally",
  },
  ext_cc_patch_orientation_flip_vertical: {
    zh: "垂直镜像",
    en: "Mirrored Vertically",
  },
  ext_cc_missing_image: {
    zh: "请先选择图片",
    en: "Choose an image first",
  },
  ext_cc_status_preparing: {
    zh: "正在生成校色预览",
    en: "Preparing calibration preview",
  },
  ext_cc_upload_progress: {
    zh: "正在上传原图 {percent}%",
    en: "Uploading source image {percent}%",
  },
  ext_cc_upload_progress_label: {
    zh: "原图上传进度",
    en: "Source image upload progress",
  },
  ext_cc_source_prepare_timeout: {
    zh: "校色器原图上传或预览生成超时。图片较大或网络较慢时可能发生，请重试或使用更快网络。",
    en: "Timed out while uploading the source image or preparing its preview. This can happen with large images or slow networks. Please retry or use a faster connection.",
  },
  ext_cc_source_prepare_failed: {
    zh: "原图上传或预览生成失败，请重试。",
    en: "Failed to upload the source image or prepare its preview. Please retry.",
  },
  ext_cc_auto_detect_timeout: {
    zh: "ColorChecker 自动识别超时。请重试，或手动点选四个色卡角点。",
    en: "ColorChecker auto detection timed out. Please retry or mark the four chart corners manually.",
  },
  ext_cc_warp_timeout: {
    zh: "ColorChecker 透视预览生成超时。请重试，或检查角点是否框住完整色卡。",
    en: "ColorChecker warp preview generation timed out. Please retry or check that the corners bound the full chart.",
  },
  ext_cc_calibrate_timeout: {
    zh: "ColorChecker 校色计算超时。请重试；大 RAW/DNG 图片可能需要更长处理时间。",
    en: "ColorChecker calibration timed out. Please retry; large RAW/DNG images can need more processing time.",
  },
  ext_cc_warp_ready: {
    zh: "透视预览已生成，可执行校色",
    en: "Warp preview is ready. You can calibrate now.",
  },
  ext_cc_warp_failed: {
    zh: "透视预览生成失败",
    en: "Failed to generate warp preview",
  },
  ext_cc_calibrate_failed: {
    zh: "校色失败",
    en: "Calibration failed",
  },
  ext_cc_result_ready: {
    zh: "校色完成，请检查结果后确认使用。",
    en: "Calibration is complete. Review the result before accepting it.",
  },
  ext_cc_metric_mean: {
    zh: "平均",
    en: "Mean",
  },
  ext_cc_metric_median: {
    zh: "中位",
    en: "Median",
  },
  ext_cc_metric_p95: {
    zh: "P95",
    en: "P95",
  },
  ext_cc_metric_worst: {
    zh: "最差",
    en: "Worst",
  },
  ext_cc_metric_worst_patch: {
    zh: "最差色块",
    en: "Worst Patch",
  },
  ext_cc_metric_delta_e00: {
    zh: "DeltaE00",
    en: "DeltaE00",
  },
  ext_cc_luminance_curve: {
    zh: "亮度曲线",
    en: "Luminance Curve",
  },
  ext_cc_no_curve: {
    zh: "暂无曲线",
    en: "No curve",
  },
  ext_cc_calibrated_badge: {
    zh: "已校色 ✓",
    en: "Calibrated ✓",
  },
  ext_cc_confirm_title: {
    zh: "校色结果确认",
    en: "Calibration Result",
  },
  ext_cc_confirm_body: {
    zh: "请检查下方校色后的图片。如果颜色看起来正确，点击「确认使用」将此校色结果用于后续提取；否则点击「重新校色」重新标记角点。",
    en: "Review the calibrated image below. If colors look correct, click Accept to use it for extraction; otherwise click Retry to re-mark corners.",
  },
  ext_cc_compare_original: {
    zh: "原图",
    en: "Original",
  },
  ext_cc_compare_calibrated: {
    zh: "校准后",
    en: "Calibrated",
  },
  ext_cc_confirm_accept: {
    zh: "确认使用",
    en: "Accept",
  },
  ext_cc_confirm_reject: {
    zh: "重新校色",
    en: "Retry",
  },
  ext_cc_main_area_hint: {
    zh: "24 色卡校色会在弹窗中进行，完成并确认后再继续选择 LUT 色卡四角。",
    en: "The 24-patch correction runs in a popup. Continue picking LUT corners after you confirm.",
  },
  ext_cc_main_area_hint_upload: {
    zh: "上传校准板照片后会自动弹出校色窗口；也可以稍后点「打开校色工具」手动打开。",
    en: "Uploading the calibration board photo opens the correction popup automatically. You can also reopen it later with Open Calibration Tool.",
  },
  ext_cc_advanced_toggle: {
    zh: "高级选项",
    en: "Advanced Options",
  },
  ext_cc_advanced_hint: {
    zh: "默认使用 3x3 矩阵校色。只有需要对比算法、采样方式或灰阶归一化时再打开。",
    en: "The default uses a 3x3 matrix. Enable this only when comparing algorithms, sampling, or gray-axis normalization.",
  },
  ext_cc_algorithm_label: {
    zh: "校色算法",
    en: "Calibration Algorithm",
  },
  ext_cc_algorithm_matrix_3x3: {
    zh: "3x3 矩阵（默认）",
    en: "3x3 Matrix (Default)",
  },
  ext_cc_algorithm_matrix_3x4: {
    zh: "3x4 仿射矩阵",
    en: "3x4 Affine Matrix",
  },
  ext_cc_algorithm_root_polynomial: {
    zh: "二阶 Root-Polynomial",
    en: "Degree-2 Root-Polynomial",
  },
  ext_cc_algorithm_auto: {
    zh: "自动选择",
    en: "Auto",
  },
  ext_cc_sampling_method_label: {
    zh: "采样方式",
    en: "Sampling Method",
  },
  ext_cc_sampling_mean: {
    zh: "平均值",
    en: "Mean",
  },
  ext_cc_sampling_median: {
    zh: "中位数",
    en: "Median",
  },
  ext_cc_gray_affine_label: {
    zh: "灰阶归一化",
    en: "Gray Normalization",
  },
  ext_cc_gray_affine_auto: {
    zh: "自动",
    en: "Auto",
  },
  ext_cc_gray_affine_enabled: {
    zh: "强制启用",
    en: "Force On",
  },
  ext_cc_gray_affine_fallback: {
    zh: "回退模式",
    en: "Fallback",
  },
  ext_cc_sample_radius_label: {
    zh: "采样半径",
    en: "Sample Radius",
  },
  ext_cc_blur_radius_label: {
    zh: "输出柔化",
    en: "Output Blur",
  },
  ext_cc_reference_label: {
    zh: "当前基准",
    en: "Reference",
  },
  ext_cc_reference_builtin: {
    zh: "内置 24 色卡基准",
    en: "Built-in 24-patch reference",
  },
  ext_cc_reference_meta: {
    zh: "{count} 个色块 · Lab 白点 {whitePoint}",
    en: "{count} patches · Lab white point {whitePoint}",
  },
  ext_cc_reference_select_title: {
    zh: "校色基准",
    en: "Calibration Reference",
  },
  ext_cc_reference_select_hint: {
    zh: "检测评分和校色拟合会使用同一个基准。",
    en: "Detection scoring and calibration fitting use the same reference.",
  },
  ext_cc_reference_select_label: {
    zh: "选择基准",
    en: "Select reference",
  },
  ext_cc_reference_group_server: {
    zh: "服务端预设",
    en: "Server presets",
  },
  ext_cc_reference_group_custom: {
    zh: "自定义基准",
    en: "Custom references",
  },
  ext_cc_reference_upload_btn: {
    zh: "上传 .xlsx",
    en: "Upload .xlsx",
  },
  ext_cc_reference_delete_btn: {
    zh: "删除自定义",
    en: "Delete custom",
  },
  ext_cc_reference_upload_ready: {
    zh: "校色基准已上传并选中",
    en: "Reference uploaded and selected",
  },
  ext_cc_reference_upload_ready_with_warnings: {
    zh: "校色基准已上传并选中，{count} 条提示",
    en: "Reference uploaded and selected with {count} warnings",
  },
  ext_cc_reference_upload_ready_session_only: {
    zh: "校色基准已用于当前会话，但浏览器阻止保存，刷新页面后需要重新上传。",
    en: "Reference is selected for this session, but the browser blocked saving it. Upload it again after refreshing.",
  },
  ext_cc_reference_upload_failed: {
    zh: "校色基准上传失败",
    en: "Reference upload failed",
  },
  ext_cc_reference_load_failed: {
    zh: "校色基准列表加载失败",
    en: "Failed to load references",
  },
  ext_cc_reference_serial: {
    zh: "SN：{serial}",
    en: "SN: {serial}",
  },
  ext_cc_algorithm_meta: {
    zh: "{method} 采样 · 灰阶 {gray}",
    en: "{method} sampling · Gray {gray}",
  },
  ext_cc_unknown_value: {
    zh: "未知",
    en: "Unknown",
  },
  ext_cc_overlay_title: {
    zh: "色卡检查图",
    en: "Patch Check View",
  },
  ext_cc_no_overlay: {
    zh: "暂无检查图",
    en: "No check view",
  },
  ext_cc_warning_title: {
    zh: "校色质量提示",
    en: "Correction Quality Notice",
  },
  ext_cc_warning_fit_metric: {
    zh: "{metric} ΔE00 为 {value}，高于建议值 {threshold}。建议检查色卡角点、采样点和光照。",
    en: "{metric} ΔE00 is {value}, above the suggested {threshold}. Check chart corners, sample points, and lighting.",
  },
  ext_cc_warning_patch_validity: {
    zh: "{total} 个色块中有 {invalid} 个未参与拟合。请检查采样点是否落在色块中心，并适当调小采样半径。",
    en: "{invalid} of {total} patches were excluded from fitting. Check that sample points are centered and reduce the sample radius if needed.",
  },
  ext_cc_warning_gray_l_not_monotonic: {
    zh: "中性灰亮度顺序不稳定。请检查灰阶色块是否被反光、阴影或错误采样影响。",
    en: "Neutral gray brightness is not monotonic. Check for glare, shadow, or misplaced gray samples.",
  },
  ext_cc_warning_gray_a_threshold: {
    zh: "中性灰 a* 偏色偏高。建议检查白平衡、光源和灰阶采样点。",
    en: "Neutral gray a* cast is high. Check white balance, lighting, and gray sample points.",
  },
  ext_cc_warning_gray_b_threshold: {
    zh: "中性灰 b* 偏色偏高。建议检查白平衡、光源和灰阶采样点。",
    en: "Neutral gray b* cast is high. Check white balance, lighting, and gray sample points.",
  },
  ext_cc_warning_gray_reference_delta: {
    zh: "{index}. {label} 灰块的 Δ{axis}* 为 {delta}（校色后 {corrected}，参考 {reference}），高于建议值 {threshold}。建议检查白平衡、光源和该灰阶采样点。",
    en: "Gray patch {index}. {label} has Δ{axis}* {delta} (corrected {corrected}, reference {reference}), above the suggested {threshold}. Check white balance, lighting, and that gray sample point.",
  },
  ext_cc_warning_negative_ratio: {
    zh: "校色后有 {value} 的像素出现负通道裁剪。建议改用默认算法或降低高级校正强度。",
    en: "{value} of corrected pixels have negative-channel clipping. Prefer the default algorithm or reduce advanced correction strength.",
  },
  ext_cc_warning_clipping_ratio: {
    zh: "校色后有 {value} 的线性 RGB 通道样本超过 1.0，导出到当前显示色域时会被裁剪。建议检查曝光，或改用更保守的算法。",
    en: "{value} of corrected linear RGB channel samples exceed 1.0 and will be clipped for the current display gamut. Check exposure or use a more conservative algorithm.",
  },
  ext_cc_delta_status_high_precision: {
    zh: "高精度",
    en: "High precision",
  },
  ext_cc_delta_status_acceptable: {
    zh: "可接受",
    en: "Acceptable",
  },
  ext_cc_delta_status_check: {
    zh: "需检查",
    en: "Check",
  },
  ext_cc_warning_exposure_drift: {
    zh: "该算法对曝光变化较敏感，结果可能随亮度变化而偏色。建议优先使用默认 3x3 矩阵。",
    en: "This algorithm is sensitive to exposure changes. Prefer the default 3x3 matrix unless you are comparing expert settings.",
  },
  ext_cc_warning_affine_bias: {
    zh: "仿射算法的偏置项较大，暗部颜色可能漂移。建议检查黑色块采样或改回 3x3 矩阵。",
    en: "The affine bias is high, so dark colors may drift. Check black-patch sampling or switch back to the 3x3 matrix.",
  },
  ext_cc_warning_generic: {
    zh: "校色结果存在质量风险。请检查角点、采样点、曝光和色卡摆放。",
    en: "The correction result has a quality risk. Check corners, samples, exposure, and chart placement.",
  },
  ext_extract_btn_label: {
    zh: "提取颜色",
    en: "Extract Colors",
  },
  ext_clear_corners: {
    zh: "清除角点",
    en: "Clear Corners",
  },
  ext_merge_5c_title: {
    zh: "5色扩展双页合并",
    en: "5-Color Extended Dual-Page Merge",
  },
  ext_merge_8c_title: {
    zh: "8色双页合并",
    en: "8-Color Dual-Page Merge",
  },
  ext_merge_8c_full_title: {
    zh: "8色完整版合并",
    en: "8-Color Full Merge",
  },
  ext_merge_5c_btn: {
    zh: "合并 5 色 LUT",
    en: "Merge 5-Color LUT",
  },
  ext_merge_8c_btn: {
    zh: "合并 8 色 LUT",
    en: "Merge 8-Color LUT",
  },
  ext_merge_8c_full_btn: {
    zh: "合并 8 色完整版 LUT",
    en: "Merge Full 8-Color LUT",
  },
  ext_pages_extracted_label: {
    zh: "已提取页数",
    en: "Extracted Pages",
  },
  ext_page_extracted: {
    zh: "已提取",
    en: "Extracted",
  },
  ext_page_not_extracted: {
    zh: "未提取",
    en: "Not extracted",
  },
  ext_page_1_label: {
    zh: "第 1 页",
    en: "Page 1",
  },
  ext_page_2_label: {
    zh: "第 2 页",
    en: "Page 2",
  },
  ext_8color_full_export_label: {
    zh: "8色完整版提取",
    en: "Full 8-Color Extraction",
  },
  ext_8color_full_export_hint: {
    zh: "如果你的校准板来自完整版 ZIP，请开启后按 1号-24号逐页提取并在全部完成后合并。",
    en: "Enable this if your calibration boards come from the full 8-color ZIP, then extract pages 1-24 and merge after all pages are complete.",
  },
  ext_8color_full_export_on: {
    zh: "全量",
    en: "Full",
  },
  ext_8color_full_export_off: {
    zh: "精简",
    en: "Compact",
  },
  ext_download_lut: {
    zh: "下载 LUT 文件 (.json)",
    en: "Download LUT File (.json)",
  },
  ext_manual_fix_hint: {
    zh: "点击右侧 LUT 预览图中的色块可手动修正颜色",
    en: "Click a cell in the LUT preview to manually fix its color",
  },
  ext_manual_fix_resolve_failed: {
    zh: "无法识别你点击的 LUT 色块，请重新提取后再试。",
    en: "Could not resolve the selected LUT cell. Re-run extraction and try again.",
  },
  ext_material_type_label: {
    zh: "耗材类型",
    en: "Material Type",
  },
  ext_palette_title: {
    zh: "调色板确认",
    en: "Palette Confirmation",
  },
  ext_palette_metadata_hint: {
    zh: "填写厂商、耗材类型，并为每个颜色记录厂商命名",
    en: "Set manufacturer, material type, and vendor color names for each entry",
  },
  ext_manufacturer_label: {
    zh: "厂商",
    en: "Manufacturer",
  },
  ext_manufacturer_placeholder: {
    zh: "输入或选择厂商",
    en: "Type or select manufacturer",
  },
  ext_manufacturer_loading: {
    zh: "正在加载耗材品牌...",
    en: "Loading material brands...",
  },
  ext_manufacturer_empty: {
    zh: "当前耗材库暂无品牌，可直接手动输入",
    en: "No brands in the current material library; you can type one",
  },
  ext_manufacturer_custom_hint: {
    zh: "可使用当前手动输入的厂商",
    en: "You can use the manually typed manufacturer",
  },
  ext_palette_internal_color_label: {
    zh: "内部通道",
    en: "Internal Slot",
  },
  ext_palette_color_name_label: {
    zh: "厂商颜色名称",
    en: "Vendor Color Name",
  },
  ext_confirm_palette_btn: {
    zh: "确认调色板",
    en: "Confirm Palette",
  },
  ext_palette_confirmed: {
    zh: "✓ 调色板已确认",
    en: "✓ Palette confirmed",
  },
  ext_canvas_warp_view: {
    zh: "定位标记图",
    en: "Corner Markers",
  },
  ext_canvas_lut_preview: {
    zh: "LUT 预览 / 点击色块修正颜色",
    en: "LUT Preview / Click cell to fix color",
  },
  ext_canvas_row: {
    zh: "行",
    en: "Row",
  },
  ext_canvas_col: {
    zh: "列",
    en: "Col",
  },
  ext_canvas_fixing: {
    zh: "修正中...",
    en: "Fixing...",
  },
  ext_canvas_confirm_fix: {
    zh: "确认修正",
    en: "Confirm Fix",
  },
  ext_canvas_cancel: {
    zh: "取消",
    en: "Cancel",
  },
  ext_canvas_upload_hint: {
    zh: "请在左侧面板上传校准板照片",
    en: "Upload a calibration board photo from the left panel",
  },
  ext_canvas_positioning_done: {
    zh: "定位完成",
    en: "Positioning Complete",
  },
  ext_canvas_click_corner: {
    zh: "请点击第 {n} 个角点: {label}",
    en: "Click corner {n}: {label}",
  },
  cal_substrate_id_label: {
    zh: "基板 ID",
    en: "Substrate ID",
  },
  cal_substrate_name_label: {
    zh: "基板名称",
    en: "Substrate Name",
  },
  cal_material_default_label: {
    zh: "默认材料",
    en: "Default Material",
  },
  cal_single_stage_layer_height_label: {
    zh: "层高",
    en: "Layer Height",
  },
  mat_gradient_generate_section_title: {
    zh: "生成设置",
    en: "Generation Settings",
  },
  mat_gradient_generate_section_desc: {
    zh: "选择你的打印层高，生成包含 3MF 打印文件和提取所需的配置包。",
    en: "Select your print layer height and generate the package containing 3MF print files and configuration needed for extraction.",
  },
  mat_gradient_generate_notice_title: {
    zh: "使用须知与线上模型",
    en: "Instructions & Online Models",
  },
  mat_gradient_generate_notice_dual_print: {
    zh: "每种耗材需要打印两张梯度卡：白底、黑底各一张。",
    en: "Each material requires printing two gradient cards: one with a white base and one with a black base.",
  },
  mat_gradient_generate_notice_config: {
    zh: "请按打印层高生成并保存配置文件包（ZIP），提取梯度卡时需要导入。使用在线模型也需要此配置包。",
    en: "Generate and save the configuration ZIP for your print layer height. Import it when extracting gradient cards, including cards printed from online models.",
  },
  mat_gradient_generate_notice_online_model: {
    zh: "也可从 MakerWorld 下载模型，请确认模型层高与所选层高一致。下载获得的积分将用于 Lumina 社区抽奖。",
    en: "Models are also available on MakerWorld. Check that the model layer height matches your selection. Download points support Lumina community giveaways.",
  },
  mat_gradient_model_open_error: {
    zh: "无法打开模型页面，请重试或复制链接到浏览器中打开。",
    en: "Could not open the model page. Try again or copy the link into your browser.",
  },
  mat_gradient_generate_online_model_link: {
    zh: "梯度卡在线模型",
    en: "Gradient Card Online Model",
  },
  mat_gradient_generate_parametric_box_link: {
    zh: "梯度卡收纳盒在线模型",
    en: "Gradient Card Parametric Storage Box",
  },
  mat_gradient_generate_btn: {
    zh: "生成配置文件包",
    en: "Generate Configuration Package",
  },
  mat_gradient_download_title: {
    zh: "下载结果",
    en: "Download Result",
  },
  mat_gradient_download_desc: {
    zh: "配置包已生成，请下载并妥善保存。在提取色彩时需要上传此 ZIP 文件。",
    en: "Configuration package generated. Please download and save it. You will need to upload this ZIP file during color extraction.",
  },
  mat_gradient_download_btn: {
    zh: "下载配置文件包 (.zip)",
    en: "Download Configuration Package (.zip)",
  },
  mat_gradient_colorchecker_hint: {
    zh: "这里的 ColorChecker 只负责先校正白底图或黑底图的颜色；确认使用后，梯度卡提取会明确标记为已校色图片来源。",
    en: "ColorChecker only corrects the white or black image first. After you accept it, gradient extraction explicitly records the image as a calibrated source.",
  },
  mat_gradient_colorchecker_white_btn: {
    zh: "校色白底图",
    en: "Calibrate White Image",
  },
  mat_gradient_colorchecker_black_btn: {
    zh: "校色黑底图",
    en: "Calibrate Black Image",
  },
  mat_gradient_colorchecker_restored_source: {
    zh: "已使用校色后的图片。后续提取会标记为校色来源，避免和原始拍摄图混用。",
    en: "Using the corrected image. Later extraction will keep it separate from original captures.",
  },
  mat_gradient_view_details_btn: {
    zh: "查看详细信息",
    en: "View Details",
  },
  mat_gradient_details_dialog_title: {
    zh: "提取详细信息",
    en: "Extraction Details",
  },
  mat_gradient_details_dialog_desc: {
    zh: "拟合参数和材料摘要的原始数据，可用于排查问题或手动校准。",
    en: "Raw fit parameters and material summary for troubleshooting or manual calibration.",
  },
  mat_gradient_details_close_btn: {
    zh: "关闭",
    en: "Close",
  },
  mat_gradient_select_dataset_btn: {
    zh: "选择数据集 ZIP",
    en: "Choose Dataset ZIP",
  },
  mat_gradient_no_dataset_selected: {
    zh: "尚未选择数据集 ZIP",
    en: "No dataset ZIP selected",
  },
  mat_gradient_extract_output_title: {
    zh: "提取输出",
    en: "Extraction Output",
  },
  mat_gradient_fit_output_title: {
    zh: "拟合输出",
    en: "Fit Output",
  },
  mat_gradient_upload_title: {
    zh: "导入生成的梯度卡ZIP",
    en: "Import Generated Gradient Card ZIP",
  },
  mat_gradient_upload_desc: {
    zh: "导入您在梯度卡生成工具中下载的zip。",
    en: "Import the ZIP you downloaded from the gradient card generation tool.",
  },
  mat_gradient_white_image_label: {
    zh: "白底梯度卡图片",
    en: "White Gradient Card Image",
  },
  mat_gradient_black_image_label: {
    zh: "黑底梯度卡图片",
    en: "Black Gradient Card Image",
  },
  mat_gradient_no_image_selected: {
    zh: "尚未选择图片",
    en: "No image selected",
  },
  mat_gradient_select_image_btn: {
    zh: "选择图片",
    en: "Choose Image",
  },
  mat_gradient_rotate_cw_btn: {
    zh: "顺时针 90°",
    en: "Rotate 90° CW",
  },
  mat_gradient_rotate_ccw_btn: {
    zh: "逆时针 90°",
    en: "Rotate 90° CCW",
  },
  mat_gradient_clear_points_btn: {
    zh: "清除角点",
    en: "Clear Corners",
  },
  mat_gradient_corner_hint_prefix: {
    zh: "已标记角点",
    en: "Corners Marked",
  },
  mat_gradient_corner_complete: {
    zh: "四角已完成，可开始提取。",
    en: "All four corners are set and ready for extraction.",
  },
  mat_gradient_white_canvas_title: {
    zh: "白底梯度卡",
    en: "White Gradient Card",
  },
  mat_gradient_black_canvas_title: {
    zh: "黑底梯度卡",
    en: "Black Gradient Card",
  },
  mat_gradient_empty_white_canvas: {
    zh: "上传白底梯度卡图片后，在这里点选四角。",
    en: "Upload the white gradient card image to mark its four corners here.",
  },
  mat_gradient_empty_black_canvas: {
    zh: "上传黑底梯度卡图片后，在这里点选四角。",
    en: "Upload the black gradient card image to mark its four corners here.",
  },
  mat_gradient_compute_btn: {
    zh: "提取耗材",
    en: "Extract Material",
  },
  mat_gradient_brand_hint: {
    zh: "填写后，该耗材将保存至 materials/<品牌>/<耗材名>/",
    en: "If set, the material is saved under materials/<brand>/<name>/",
  },
  mat_gradient_brand_loading: {
    zh: "正在加载已有品牌...",
    en: "Loading saved brands...",
  },
  mat_gradient_brand_empty: {
    zh: "暂无已有品牌，可直接输入新品牌",
    en: "No saved brands yet. You can type a new brand directly.",
  },
  mat_gradient_brand_create_option: {
    zh: "新增品牌：{brand}",
    en: "Create brand: {brand}",
  },
  mat_gradient_save_material_btn: {
    zh: "保存耗材档案",
    en: "Save Material Archive",
  },
  mat_gradient_share_after_save: {
    zh: "保存后顺手分享到公共耗材库",
    en: "Share to public material library after saving",
  },
  mat_gradient_share_after_save_hint: {
    zh: "默认不勾选；保存成功后自动弹出投稿确认框，并预填品牌、名称及刚上传的双底色卡照，保留你的署名并遵循 Lumina 数据协议",
    en: "Off by default. Opens the contribution dialog after saving with your brand, name, and uploaded white/black card photos pre-filled, keeping your attribution under the Lumina Data License.",
  },
  mat_gradient_warp_preview_title: {
    zh: "透视校正预览",
    en: "Perspective Warp Preview",
  },
  mat_gradient_sample_boxes_hint: {
    zh: "方框表示实际取色区域。",
    en: "Boxes indicate the actual sampled regions.",
  },
  mat_gradient_estimated_color_title: {
    zh: "计算出的耗材颜色",
    en: "Estimated Material Color",
  },
  mat_gradient_rgb_label: {
    zh: "RGB",
    en: "RGB",
  },
  mat_gradient_hex_label: {
    zh: "HEX",
    en: "HEX",
  },
  mat_gradient_mean_delta_e_label: {
    zh: "平均 ΔE",
    en: "Mean ΔE",
  },
  mat_gradient_max_delta_e_label: {
    zh: "最大 ΔE",
    en: "Max ΔE",
  },
  mat_gradient_rmse_linear_label: {
    zh: "线性 RMSE",
    en: "Linear RMSE",
  },
  mat_gradient_channel_rmse_label: {
    zh: "通道 RMSE",
    en: "Channel RMSE",
  },
  mat_gradient_channel_rmse_value: {
    zh: "红 {r} / 绿 {g} / 蓝 {b}",
    en: "R {r} / G {g} / B {b}",
  },
  mat_gradient_orientation_title: {
    zh: "方向检测",
    en: "Orientation Detection",
  },
  mat_gradient_orientation_reliable: {
    zh: "可靠",
    en: "Reliable",
  },
  mat_gradient_orientation_unreliable: {
    zh: "置信度低",
    en: "Low Confidence",
  },
  mat_gradient_white_orientation_label: {
    zh: "白底方向",
    en: "White Orientation",
  },
  mat_gradient_black_orientation_label: {
    zh: "黑底方向",
    en: "Black Orientation",
  },
  mat_gradient_delta_e_gap_label: {
    zh: "ΔE 差距",
    en: "ΔE Gap",
  },
  mat_gradient_anchor_section_desc: {
    zh: "请告诉系统照片上「露出底板的纯色块」位于哪个角。先按 1.左上 → 2.右上 → 3.右下 → 4.左下 顺序点选 4 个角，再选这里。若不确定可保留「自动检测」。",
    en: "Tell the system which screen corner holds the pure substrate block (the only patch where the bare board shows through). Pick the four corners in 1.top-left → 2.top-right → 3.bottom-right → 4.bottom-left order first, then choose here. Leave on \"Auto detect\" if unsure.",
  },
  mat_gradient_white_anchor_label: {
    zh: "纯白色块位置",
    en: "Pure White Block Position",
  },
  mat_gradient_black_anchor_label: {
    zh: "纯黑色块位置",
    en: "Pure Black Block Position",
  },
  mat_gradient_anchor_option_auto: {
    zh: "自动检测（推荐）",
    en: "Auto detect (recommended)",
  },
  mat_gradient_corner_pick_order_hint: {
    zh: "请按 1.左上 → 2.右上 → 3.右下 → 4.左下 顺序点选 4 个角。",
    en: "Click the four corners in 1.top-left → 2.top-right → 3.bottom-right → 4.bottom-left order.",
  },
  mat_gradient_aggregation_section_title: {
    zh: "合并诊断",
    en: "Merge Diagnostics",
  },
  mat_gradient_aggregation_method_label: {
    zh: "聚合方式",
    en: "Aggregation Method",
  },
  mat_gradient_aggregation_method_mean: {
    zh: "参数均值兜底",
    en: "Parameter-mean fallback",
  },
  mat_gradient_aggregation_selection_strategy_label: {
    zh: "选择策略",
    en: "Selection Strategy",
  },
  mat_gradient_aggregation_strategy_bias_filter_v1: {
    zh: "偏置硬过滤",
    en: "Bias filter",
  },
  mat_gradient_aggregation_runs_used: {
    zh: "{{used}} / {{total}} 次校准参与本次重拟合",
    en: "{{used}} of {{total}} verification runs participated in this refit",
  },
  mat_gradient_aggregation_run_label: {
    zh: "第 {{index}} 次校准",
    en: "Run #{{index}}",
  },
  mat_gradient_aggregation_run_fresh_badge: {
    zh: "本次新增",
    en: "Fresh",
  },
  mat_gradient_aggregation_run_excluded_badge: {
    zh: "已排除",
    en: "Excluded",
  },
  mat_gradient_aggregation_run_included_badge: {
    zh: "已采纳",
    en: "Included",
  },
  mat_gradient_aggregation_no_excluded: {
    zh: "本次合并未排除任何历史校准。",
    en: "No historical runs were excluded by the bias filter for this merge.",
  },
  mat_gradient_aggregation_excluded_reason_bias_filter: {
    zh: "偏置硬过滤",
    en: "Bias filter",
  },
  mat_gradient_white_signal_label: {
    zh: "白底信号",
    en: "White Signal",
  },
  mat_gradient_black_signal_label: {
    zh: "黑底信号",
    en: "Black Signal",
  },
  mat_gradient_signal_flat_badge: {
    zh: "信号过弱",
    en: "Low Signal",
  },
  mat_gradient_manual_override_badge: {
    zh: "手动指定",
    en: "Manual",
  },
  mat_gradient_signal_flat_hint: {
    zh: "此基底梯度极弱（采样格颜色几乎一致），自动方向检测可能不可靠。建议在上方手动选择「色块位置」对应的角。",
    en: "This substrate's gradient is very weak (sample cells are nearly identical). Auto orientation detection may be unreliable — pick the matching anchor in the \"Pure Block Position\" selector above.",
  },
  mat_gradient_verification_mode_title: {
    zh: "当前正在进行耗材复验",
    en: "Material Re-Verification Active",
  },
  mat_gradient_verification_mode_desc: {
    zh: "目标耗材：{materialName}。当前已累计 {count} 次验证；本次保存后会继续聚合参数。",
    en: "Target material: {materialName}. There are already {count} verification runs; saving this run will further aggregate the parameters.",
  },
  mat_gradient_verification_name_label: {
    zh: "复验目标耗材",
    en: "Verification Target Material",
  },
  mat_gradient_verification_name_desc: {
    zh: "当前为已有耗材做复验。已累计 {count} 次验证，本次结果会并入同一档案。",
    en: "You are re-verifying an existing material. There are already {count} runs and this result will be merged into the same archive.",
  },
  mat_gradient_save_verification_btn: {
    zh: "保存验证结果",
    en: "Save Verification Result",
  },
  mat_gradient_save_merge_btn: {
    zh: "合并结果",
    en: "Merge Result",
  },
  mat_gradient_save_override_btn: {
    zh: "覆盖结果",
    en: "Override",
  },
  mat_gradient_cancel_verification_btn: {
    zh: "取消复验",
    en: "Cancel Re-Verification",
  },
  ext_single_stage_download_stage_a: {
    zh: "导出预测模型参数 (stage_A_parameters.json)",
    en: "Export Predictive Model Parameters (stage_A_parameters.json)",
  },
  ext_single_stage_fit_summary_title: {
    zh: "Stage A 拟合摘要",
    en: "Stage A Fit Summary",
  },
  ext_single_stage_warnings_title: {
    zh: "提取警告",
    en: "Extraction Warnings",
  },
};
