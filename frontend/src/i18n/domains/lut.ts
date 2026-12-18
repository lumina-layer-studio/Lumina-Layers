import type { TranslationEntry } from "../translations";

export const lutTranslations: Record<string, TranslationEntry> = {
  lut_manager_primary_label: {
    zh: "主 LUT",
    en: "Primary LUT",
  },
  lut_manager_primary_placeholder: {
    zh: "选择主 LUT...",
    en: "Select primary LUT...",
  },
  lut_manager_loading: {
    zh: "加载中...",
    en: "Loading...",
  },
  lut_manager_primary_mode_invalid: {
    zh: "主 LUT 必须为 6-Color 或 8-Color 模式",
    en: "Primary LUT must be 6-Color or 8-Color mode",
  },
  lut_manager_secondary_label: {
    zh: "副 LUT",
    en: "Secondary LUTs",
  },
  lut_manager_no_secondary: {
    zh: "无可用的副 LUT",
    en: "No secondary LUTs available",
  },
  lut_manager_select_primary_first: {
    zh: "请先选择主 LUT",
    en: "Please select a primary LUT first",
  },
  lut_manager_dedup_label: {
    zh: "去重阈值",
    en: "Dedup Threshold",
  },
  lut_manager_dedup_hint: {
    zh: "0 = 仅精确去重，值越大去除越多相近色",
    en: "0 = exact dedup only, higher = remove more similar colors",
  },
  lut_manager_merge_btn: {
    zh: "合并并保存",
    en: "Merge & Save",
  },
  lut_manager_merge_success: {
    zh: "✓ 合并成功！",
    en: "✓ Merge successful!",
  },
  lut_manager_merge_before: {
    zh: "合并前",
    en: "Before",
  },
  lut_manager_merge_after: {
    zh: "合并后",
    en: "After",
  },
  lut_manager_exact_dupes: {
    zh: "精确去重",
    en: "Exact dupes",
  },
  lut_manager_similar_removed: {
    zh: "相近色去除",
    en: "Similar removed",
  },
  lut_manager_file: {
    zh: "文件",
    en: "File",
  },
  lut_manager_close_error: {
    zh: "关闭错误",
    en: "Close error",
  },
  lut_manager_mode_summary: {
    zh: "模式 {mode} · 共 {count} 色",
    en: "Mode {mode} · {count} colors",
  },
  lut_manager_selected_count: {
    zh: "已选择 {count} 个副 LUT",
    en: "{count} secondary LUTs selected",
  },
  lut_details_query_label: {
    zh: "筛选 LUT",
    en: "Filter LUTs",
  },
  lut_details_query_placeholder: {
    zh: "输入名称、材料或别名",
    en: "Search by name, material, or alias",
  },
  lut_details_manufacturer_label: {
    zh: "制造商",
    en: "Manufacturer",
  },
  lut_details_manufacturer_placeholder: {
    zh: "选择制造商...",
    en: "Select manufacturer...",
  },
  lut_details_lut_label: {
    zh: "LUT 方案",
    en: "LUT",
  },
  lut_details_lut_placeholder: {
    zh: "选择 LUT...",
    en: "Select LUT...",
  },
  lut_details_load_action: {
    zh: "加载 LUT",
    en: "Load LUT",
  },
  lut_details_load_hint: {
    zh: "选择 LUT 后点击加载。",
    en: "Select a LUT, then click load.",
  },
  lut_details_pending_loaded_notice: {
    zh: "当前显示的是已加载 LUT，点击加载后更新。",
    en: "You are viewing the loaded LUT. Click load to update it.",
  },
  lut_details_loading_selected: {
    zh: "正在加载所选 LUT...",
    en: "Loading selected LUT...",
  },
  lut_details_catalog_loading: {
    zh: "正在加载 LUT 目录...",
    en: "Loading LUT catalog...",
  },
  lut_details_close_error: {
    zh: "关闭错误",
    en: "Dismiss error",
  },
  lut_details_no_matches: {
    zh: "没有匹配的 LUT，请调整筛选条件。",
    en: "No LUTs match the current filters.",
  },
  lut_details_summary_title: {
    zh: "摘要",
    en: "Summary",
  },
  lut_details_summary_desc: {
    zh: "当前 LUT 的基本信息。",
    en: "Core information for the current LUT.",
  },
  lut_details_no_detail: {
    zh: "请选择一个 LUT。",
    en: "Select a LUT.",
  },
  lut_details_loading: {
    zh: "加载详情中...",
    en: "Loading details...",
  },
  lut_details_error_load_catalog: {
    zh: "LUT 详情目录加载失败",
    en: "Failed to load LUT details catalog",
  },
  lut_details_error_load_detail: {
    zh: "LUT 详情加载失败",
    en: "Failed to load LUT details",
  },
  lut_details_summary_name: {
    zh: "名称",
    en: "Name",
  },
  lut_details_summary_manufacturer: {
    zh: "制造商",
    en: "Manufacturer",
  },
  lut_details_summary_material: {
    zh: "材料",
    en: "Material",
  },
  lut_details_summary_color_mode: {
    zh: "色彩模式",
    en: "Color Mode",
  },
  lut_details_summary_color_count: {
    zh: "颜色数",
    en: "Color Count",
  },
  lut_details_summary_source_kind: {
    zh: "来源类型",
    en: "Source Kind",
  },
  lut_details_summary_path: {
    zh: "公开引用",
    en: "Public reference",
  },
  lut_details_metadata_title: {
    zh: "类型化元数据",
    en: "Typed Metadata",
  },
  lut_details_metadata_desc: {
    zh: "结构化参数与打印设置。",
    en: "Structured parameters and print settings.",
  },
  lut_details_metadata_schema: {
    zh: "Schema",
    en: "Schema",
  },
  lut_details_metadata_manufacturer_source: {
    zh: "制造商来源",
    en: "Manufacturer Source",
  },
  lut_details_metadata_material_source: {
    zh: "材料来源",
    en: "Material Source",
  },
  lut_details_metadata_max_color_layers: {
    zh: "最大颜色层数",
    en: "Max Color Layers",
  },
  lut_details_metadata_layer_height: {
    zh: "层高",
    en: "Layer Height",
  },
  lut_details_metadata_line_width: {
    zh: "线宽",
    en: "Line Width",
  },
  lut_details_metadata_base_layers: {
    zh: "底层数",
    en: "Base Layers",
  },
  lut_details_metadata_base_channel: {
    zh: "基础通道",
    en: "Base Channel",
  },
  lut_details_metadata_layer_order: {
    zh: "层顺序",
    en: "Layer Order",
  },
  lut_details_metadata_coverage: {
    zh: "覆盖统计",
    en: "Coverage",
  },
  lut_details_coverage_summary: {
    zh: "{entries} 条记录 / {points} 个点",
    en: "{entries} entries / {points} plotted points",
  },
  lut_details_capabilities_title: {
    zh: "能力",
    en: "Capabilities",
  },
  lut_details_capabilities_desc: {
    zh: "该 LUT 声明的能力。",
    en: "Capabilities declared by this LUT.",
  },
  lut_details_capabilities_empty: {
    zh: "无能力信息",
    en: "No capabilities",
  },
  lut_details_supported_modes_title: {
    zh: "支持模式",
    en: "Supported Modes",
  },
  lut_details_supported_modes_desc: {
    zh: "可用的层数与层高组合。",
    en: "Available layer-count and layer-height combinations.",
  },
  lut_details_supported_modes_empty: {
    zh: "无支持模式",
    en: "No supported modes",
  },
  lut_details_supported_mode_item: {
    zh: "{layers} 层 · {height} mm",
    en: "{layers} layers · {height} mm",
  },
  lut_details_raw_metadata_title: {
    zh: "LUT 原始元数据",
    en: "Raw LUT Metadata",
  },
  lut_details_raw_metadata_desc: {
    zh: "",
    en: "",
  },
  lut_details_no_raw_metadata: {
    zh: "{}",
    en: "{}",
  },
  lut_details_palette_title: {
    zh: "调色板",
    en: "Palette",
  },
  lut_details_palette_desc: {
    zh: "颜色、材料与色值对应关系。",
    en: "Color, material, and color-value mappings.",
  },
  lut_details_palette_count: {
    zh: "{count} 项",
    en: "{count} entries",
  },
  lut_details_palette_color: {
    zh: "颜色",
    en: "Color",
  },
  lut_details_palette_material: {
    zh: "材料",
    en: "Material",
  },
  lut_details_palette_hex: {
    zh: "HEX",
    en: "Hex",
  },
  lut_details_palette_unknown: {
    zh: "未知",
    en: "Unknown",
  },
  lut_details_no_palette: {
    zh: "没有调色板数据。",
    en: "No palette data.",
  },
  lut_details_lab_chart_title: {
    zh: "Lab 图",
    en: "Lab Chart",
  },
  lut_details_lab_chart_desc: {
    zh: "显示颜色在 Lab a*/b* 平面上的分布。X 轴为 a*，负方向偏绿、正方向偏红；Y 轴为 b*，负方向偏蓝、正方向偏黄。亮度维度 L* 在该图中不显示。",
    en: "Shows the color distribution on the Lab a*/b* plane. The X axis is a*, with negative values toward green and positive values toward red; the Y axis is b*, with negative values toward blue and positive values toward yellow. The L* lightness dimension is not shown in this chart.",
  },
  lut_details_lab_chart_3d_desc: {
    zh: "显示颜色在 Lab 三维空间中的分布。X 轴为 a*，负方向偏绿、正方向偏红；Y 轴为 L*，负方向更暗、正方向更亮；Z 轴为 b*，负方向偏蓝、正方向偏黄。",
    en: "Shows the color distribution in the Lab 3D space. The X axis is a*, with negative values toward green and positive values toward red; the Y axis is L*, with negative values darker and positive values lighter; the Z axis is b*, with negative values toward blue and positive values toward yellow.",
  },
  lut_details_lab_view_2d: {
    zh: "2D",
    en: "2D",
  },
  lut_details_lab_view_3d: {
    zh: "3D",
    en: "3D",
  },
  lut_details_lab_chart_x: {
    zh: "a* 轴",
    en: "a* axis",
  },
  lut_details_lab_chart_y: {
    zh: "b* 轴",
    en: "b* axis",
  },
  lut_details_lab_chart_footer: {
    zh: "L 范围: {lRange} | a 范围: {aRange} | b 范围: {bRange}",
    en: "L range: {lRange} | a range: {aRange} | b range: {bRange}",
  },
  lut_details_lab_3d_axis_x: {
    zh: "X = a*（-绿 / +红）",
    en: "X = a* (-green / +red)",
  },
  lut_details_lab_3d_axis_y: {
    zh: "Y = L*（暗 → 亮）",
    en: "Y = L* (dark -> light)",
  },
  lut_details_lab_3d_axis_z: {
    zh: "Z = b*（-蓝 / +黄）",
    en: "Z = b* (-blue / +yellow)",
  },
  lut_details_lab_3d_loading_hull: {
    zh: "正在生成 3D 外壳...",
    en: "Generating the 3D hull...",
  },
  lut_details_lab_3d_error_hull: {
    zh: "3D 外壳生成失败，已仅显示点云。",
    en: "The 3D hull failed to generate. Only the point cloud is shown.",
  },
  lut_details_lab_3d_reference_toggle: {
    zh: "参考切片",
    en: "Reference Slice",
  },
  lut_details_lab_3d_reference_status: {
    zh: "参考切片 · L* {lightness}",
    en: "Reference Slice · L* {lightness}",
  },
  lut_details_lab_3d_reference_slider: {
    zh: "参考切片 L*",
    en: "Reference Slice L*",
  },
  lut_details_rgb_chart_title: {
    zh: "RGB 投影视图",
    en: "RGB Projection Chart",
  },
  lut_details_rgb_chart_desc: {
    zh: "显示颜色在 RGB 空间中的整体分布趋势。由于采用二维等距投影表示，沿 R=G=B 的中性轴，也就是黑到白的第三维度，在该图中不直接显示，因此不适合用于精确读取单独通道值。",
    en: "Shows the overall distribution trend in RGB space. Because this chart uses a 2D isometric projection, the third dimension along the neutral R=G=B axis, from black to white, is not shown directly, so the chart is not suitable for precise single-channel readings.",
  },
  lut_details_rgb_chart_x: {
    zh: "投影 X",
    en: "Projection X",
  },
  lut_details_rgb_chart_y: {
    zh: "投影 Y",
    en: "Projection Y",
  },
  lut_details_rgb_chart_footer: {
    zh: "原始通道范围 R: {rRange} | G: {gRange} | B: {bRange}",
    en: "Raw channel ranges R: {rRange} | G: {gRange} | B: {bRange}",
  },
  lut_details_hue_lightness_chart_title: {
    zh: "色相 × 相对亮度",
    en: "Hue × Relative Lightness",
  },
  lut_details_hue_lightness_chart_desc: {
    zh: "显示各色相上的相对亮度分布，用于观察不同色相对应的亮度覆盖情况。饱和度维度在该图中不显示。",
    en: "Shows the relative lightness distribution across hues, so you can inspect the lightness coverage for each hue. The saturation dimension is not shown in this chart.",
  },
  lut_details_hue_lightness_chart_x: {
    zh: "色相 (°)",
    en: "Hue (°)",
  },
  lut_details_hue_lightness_chart_y: {
    zh: "相对亮度 (%)",
    en: "Relative Lightness (%)",
  },
  lut_details_hue_lightness_chart_footer: {
    zh: "相对亮度范围: {lRange} | 色相范围: {hRange}",
    en: "Relative lightness range: {lRange} | Hue range: {hRange}",
  },
  lut_details_hue_chroma_chart_title: {
    zh: "色相 × 饱和度",
    en: "Hue × Saturation",
  },
  lut_details_hue_chroma_chart_desc: {
    zh: "显示各色相上的相对饱和度分布，用于观察不同色相对应的饱和度覆盖情况。亮度维度在该图中不显示。",
    en: "Shows the relative saturation distribution across hues, so you can inspect the saturation coverage for each hue. The lightness dimension is not shown in this chart.",
  },
  lut_details_hue_chroma_chart_x: {
    zh: "色相 (°)",
    en: "Hue (°)",
  },
  lut_details_hue_chroma_chart_y: {
    zh: "相对饱和度 (%)",
    en: "Relative Saturation (%)",
  },
  lut_details_hue_chroma_chart_footer: {
    zh: "相对饱和度范围: {cRange} | 色相范围: {hRange}",
    en: "Relative saturation range: {cRange} | Hue range: {hRange}",
  },
  lut_details_hue_chart_omitted_neutral: {
    zh: "低饱和、色相未定义的点未显示：{count}",
    en: "Low-saturation points with undefined hue are not shown: {count}",
  },
  lut_details_no_chart_points: {
    zh: "暂无点位数据",
    en: "No point data available",
  },
  lut_compare_desc: {
    zh: "按同配方比较两个 LUT 的颜色偏移，适用于耗材、批次和重复校准的一致性分析。",
    en: "Compare two LUTs by shared recipe to measure material, batch, and calibration drift.",
  },
  lut_compare_lut_a_label: {
    zh: "基准 LUT",
    en: "Baseline LUT",
  },
  lut_compare_lut_b_label: {
    zh: "对比 LUT",
    en: "Comparison LUT",
  },
  lut_compare_lut_a_placeholder: {
    zh: "选择基准 LUT...",
    en: "Select baseline LUT...",
  },
  lut_compare_lut_b_placeholder: {
    zh: "选择对比 LUT...",
    en: "Select comparison LUT...",
  },
  lut_compare_compare_btn: {
    zh: "开始对比",
    en: "Compare LUTs",
  },
  lut_compare_result_title: {
    zh: "对比结果",
    en: "Comparison Result",
  },
  lut_compare_summary: {
    zh: "已比较 {lutA} 与 {lutB} 的 {count} 个共享配方。",
    en: "Compared {count} shared recipes between {lutA} and {lutB}.",
  },
  lut_compare_matched: {
    zh: "共享配方",
    en: "Shared Recipes",
  },
  lut_compare_coverage_a: {
    zh: "A 覆盖率",
    en: "A Coverage",
  },
  lut_compare_coverage_b: {
    zh: "B 覆盖率",
    en: "B Coverage",
  },
  lut_compare_mean: {
    zh: "平均 ΔE00",
    en: "Mean ΔE00",
  },
  lut_compare_p95: {
    zh: "P95 ΔE00",
    en: "P95 ΔE00",
  },
  lut_compare_max: {
    zh: "最大 ΔE00",
    en: "Max ΔE00",
  },
  lut_compare_identical: {
    zh: "RGB 完全一致",
    en: "Exact RGB Matches",
  },
  lut_compare_warnings_title: {
    zh: "注意事项",
    en: "Warnings",
  },
  lut_compare_warning_mode_mismatch: {
    zh: "LUT 模式不一致：{modeA} vs {modeB}",
    en: "LUT modes differ: {modeA} vs {modeB}",
  },
  lut_compare_warning_layer_count_mismatch: {
    zh: "配方层数不一致：{countA} vs {countB}",
    en: "Recipe layer counts differ: {countA} vs {countB}",
  },
  lut_compare_warning_layer_height_mismatch: {
    zh: "层高不一致：{values}",
    en: "Layer heights differ: {values}",
  },
  lut_compare_warning_line_width_mismatch: {
    zh: "线宽不一致：{values}",
    en: "Line widths differ: {values}",
  },
  lut_compare_warning_no_shared_recipes: {
    zh: "没有共享配方，统计结果已归零。",
    en: "No shared recipes were found, so comparison metrics were zeroed.",
  },
  lut_compare_warning_row_mismatch: {
    zh: "{label} 的 rgb/stacks 行数不一致：rgb={rgb}，stacks={stacks}；已仅使用前 {used} 行。",
    en: "{label} has mismatched rgb/stacks rows: rgb={rgb}, stacks={stacks}; only the first {used} rows were used.",
  },
  lut_compare_warning_duplicate_recipes: {
    zh: "{label} 存在 {count} 条重复配方记录；每个配方仅保留第一条。",
    en: "{label} contains {count} duplicate recipe rows; only the first row for each recipe was kept.",
  },
  lut_compare_warning_generic: {
    zh: "对比过程中返回了额外警告，请结合结果谨慎解读。",
    en: "Additional warnings were returned during comparison; please interpret the result with care.",
  },
  lut_compare_worst_title: {
    zh: "最大差异配方",
    en: "Largest Recipe Diffs",
  },
  lut_compare_worst_desc: {
    zh: "展示共享配方中差异最大的若干条目，帮助快速定位色偏最明显的配方。",
    en: "Shows the shared recipes with the largest differences so the biggest color shifts are easy to spot.",
  },
  lut_compare_delta: {
    zh: "ΔE00",
    en: "ΔE00",
  },
  lut_compare_no_result: {
    zh: "选择两个 LUT 后即可开始对比。",
    en: "Select two LUTs to start comparing.",
  },
  lut_compare_no_diffs: {
    zh: "当前没有可展示的共享配方差异。",
    en: "There are no shared recipe diffs to display.",
  },
  five_color_lut_label: {
    zh: "LUT 选择",
    en: "LUT Selection",
  },
  five_color_palette: {
    zh: "基础色板",
    en: "Base Palette",
  },
  five_color_match_title: {
    zh: "按色值查询",
    en: "Match by color value",
  },
  five_color_match_desc: {
    zh: "输入目标 Hex 色值，从当前色卡中按标准最近邻匹配配方。",
    en: "Enter a target Hex value and match the nearest recipe from the current LUT card.",
  },
  five_color_match_input_label: {
    zh: "目标色值",
    en: "Target Hex",
  },
  five_color_match_input_placeholder: {
    zh: "#RRGGBB",
    en: "#RRGGBB",
  },
  five_color_match_button: {
    zh: "匹配配方",
    en: "Match recipe",
  },
  five_color_match_target: {
    zh: "目标色",
    en: "Target",
  },
  five_color_match_matched: {
    zh: "匹配色",
    en: "Matched",
  },
  five_color_match_rgb_value: {
    zh: "RGB {value}",
    en: "RGB {value}",
  },
  five_color_match_delta: {
    zh: "ΔE",
    en: "Delta E",
  },
  five_color_match_position: {
    zh: "色卡位置",
    en: "Card position",
  },
  five_color_match_card: {
    zh: "色卡 {card}",
    en: "Card {card}",
  },
  five_color_match_row: {
    zh: "第 {row} 行",
    en: "Row {row}",
  },
  five_color_match_col: {
    zh: "第 {col} 列",
    en: "Column {col}",
  },
  five_color_match_recipe: {
    zh: "匹配配方",
    en: "Matched recipe",
  },
  five_color_match_neighborhood: {
    zh: "虚拟小色卡",
    en: "Virtual card",
  },
  five_color_match_empty_cell: {
    zh: "空位",
    en: "Empty cell",
  },
  five_color_match_recipe_unavailable: {
    zh: "已找到最接近的色卡颜色，但该行无法反推出配方。",
    en: "The nearest LUT color was found, but this row cannot be converted into a recipe.",
  },
  five_color_match_recipe_unavailable_title: {
    zh: "无法生成配方",
    en: "Recipe unavailable",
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
  five_color_error_download_swatch_failed: {
    zh: "色卡下载失败",
    en: "Swatch download failed",
  },
  five_color_error_generic: {
    zh: "五色操作失败",
    en: "Five-color operation failed",
  },
  five_color_actions: {
    zh: "操作",
    en: "Actions",
  },
  five_color_lut_placeholder: {
    zh: "请选择 LUT",
    en: "Select LUT",
  },
  five_color_clear: {
    zh: "清除",
    en: "Clear",
  },
  five_color_undo: {
    zh: "撤销",
    en: "Undo",
  },
  five_color_add_to_list: {
    zh: "加入配方收藏",
    en: "Add to collection",
  },
  five_color_already_in_list: {
    zh: "已在收藏",
    en: "Already in collection",
  },
  five_color_collection_title: {
    zh: "配方收藏",
    en: "Recipe collection",
  },
  five_color_collection_count: {
    zh: "共 {count} 条",
    en: "{count} item(s)",
  },
  five_color_collection_empty: {
    zh: "尚未收藏任何配方",
    en: "No recipes collected yet",
  },
  five_color_collection_clear: {
    zh: "清空收藏",
    en: "Clear collection",
  },
  five_color_remove_recipe: {
    zh: "移除此配方",
    en: "Remove this recipe",
  },
  five_color_swatch_block_size: {
    zh: "色块尺寸 (mm)",
    en: "Block size (mm)",
  },
  five_color_swatch_gap: {
    zh: "色块间距 (mm)",
    en: "Gap (mm)",
  },
  five_color_swatch_cols: {
    zh: "每行列数",
    en: "Columns per row",
  },
  five_color_swatch_structure: {
    zh: "色卡结构",
    en: "Swatch structure",
  },
  five_color_swatch_single_sided: {
    zh: "单面",
    en: "Single-sided",
  },
  five_color_swatch_double_sided: {
    zh: "双面",
    en: "Double-sided",
  },
  five_color_swatch_legend_alt: {
    zh: "色卡预览图",
    en: "Swatch preview",
  },
  five_color_generate_swatch: {
    zh: "生成色卡",
    en: "Generate swatch",
  },
  five_color_generating_swatch: {
    zh: "生成中...",
    en: "Generating...",
  },
  five_color_download_swatch: {
    zh: "下载色卡",
    en: "Download swatch",
  },
  five_color_reverse: {
    zh: "反序",
    en: "Reverse",
  },
  five_color_query: {
    zh: "查询",
    en: "Query",
  },
  five_color_query_loading: {
    zh: "查询中...",
    en: "Querying...",
  },
  five_color_close_error: {
    zh: "关闭错误",
    en: "Close error",
  },
  five_color_result_lut_row_index: {
    zh: "LUT 行索引（0 起）",
    en: "LUT row index (0-based)",
  },
  five_color_result_panel: {
    zh: "查询结果",
    en: "Query Result",
  },
  five_color_not_found: {
    zh: "未找到匹配",
    en: "No match found",
  },
  five_color_not_found_message: {
    zh: "当前颜色顺序没有对应的色卡记录。",
    en: "The current color order does not match a LUT record.",
  },
  five_color_selection_progress: {
    zh: "已选择 {count}/{total} 种颜色，请继续完成配方。",
    en: "{count}/{total} colors selected. Keep building the recipe.",
  },
  five_color_viewing_face: {
    zh: "观赏面",
    en: "Viewing Face",
  },
  five_color_bottom_face: {
    zh: "底面",
    en: "Bottom",
  },
  five_color_select_color: {
    zh: "选择颜色 {name} ({hex})",
    en: "Select color {name} ({hex})",
  },
  five_color_no_base_colors: {
    zh: "未加载到基础颜色",
    en: "No base colors loaded",
  },
  five_color_select_lut_first: {
    zh: "请先选择 LUT 以加载基础颜色",
    en: "Select a LUT to load base colors",
  },
  common_not_available: {
    zh: "不可用",
    en: "N/A",
  },
  five_color_combinations_loaded: {
    zh: "已加载 {count} 个有效组合",
    en: "{count} valid combinations loaded",
  },
  five_color_combinations_hint: {
    zh: "灰色选项表示当前选择路径下不可用的组合。",
    en: "Gray items are unavailable for the current selection path.",
  },
  five_color_not_found_suggestions_title: {
    zh: "建议操作：",
    en: "Suggestions:",
  },
  five_color_not_found_tip_reverse: {
    zh: "尝试使用反转操作来反转颜色顺序。",
    en: "Try the reverse order with the reverse action.",
  },
  five_color_not_found_tip_change: {
    zh: "尝试不同的颜色组合。",
    en: "Try a different color combination.",
  },
  five_color_not_found_tip_gray: {
    zh: "灰色选项表示该位置上的无效组合。",
    en: "Gray options indicate invalid combinations at that position.",
  },
  lut_info_schema_label: {
    zh: "Schema",
    en: "Schema",
  },
  lut_info_capabilities_label: {
    zh: "能力",
    en: "Capabilities",
  },
  lut_info_predictive_enabled: {
    zh: "支持预测式匹配",
    en: "Predictive match enabled",
  },
  lut_info_predictive_disabled: {
    zh: "仅传统查表",
    en: "Legacy lookup only",
  },
  lut_info_dynamic_enabled: {
    zh: "支持动态层高",
    en: "Dynamic layer height enabled",
  },
  lut_info_dynamic_disabled: {
    zh: "固定层高",
    en: "Fixed layer height",
  },
  lut_info_dynamic_count_enabled: {
    zh: "支持动态层数",
    en: "Dynamic layer count enabled",
  },
  lut_info_dynamic_count_disabled: {
    zh: "固定层数",
    en: "Fixed layer count",
  },
  lut_info_custom_recipe_enabled: {
    zh: "支持自定义配方",
    en: "Custom recipe enabled",
  },
  lut_info_custom_recipe_disabled: {
    zh: "不支持自定义配方",
    en: "Custom recipe unavailable",
  },
  lut_info_source_kind_label: {
    zh: "来源类型",
    en: "Source Kind",
  },
  lut_info_supported_modes_label: {
    zh: "支持模式",
    en: "Supported Modes",
  },
  lut_info_capability_legacy_lookup: {
    zh: "传统查表",
    en: "Legacy lookup",
  },
  lut_info_capability_predictive_match: {
    zh: "预测式匹配",
    en: "Predictive match",
  },
  lut_info_capability_predictive_model: {
    zh: "预测模型",
    en: "Predictive model",
  },
  lut_info_capability_dynamic_layer_height: {
    zh: "动态层高",
    en: "Dynamic layer height",
  },
  lut_info_capability_dynamic_layer_count: {
    zh: "动态层数",
    en: "Dynamic layer count",
  },
  lut_info_capability_custom_recipe: {
    zh: "自定义配方",
    en: "Custom recipe",
  },
  lut_info_capability_native_reference: {
    zh: "原生参考源",
    en: "Native reference",
  },
  lut_compare_warning_schema_mismatch: {
    zh: "Schema 版本不一致：{schemaA} vs {schemaB}",
    en: "Schema versions differ: {schemaA} vs {schemaB}",
  },
  lut_compare_warning_predictive_mismatch: {
    zh: "预测式匹配支持不一致：{valueA} vs {valueB}",
    en: "Predictive match support differs: {valueA} vs {valueB}",
  },
  lut_compare_warning_dynamic_mismatch: {
    zh: "动态层高支持不一致：{valueA} vs {valueB}",
    en: "Dynamic layer height support differs: {valueA} vs {valueB}",
  },
  lut_library_upload_btn: {
    zh: "导入 LUT 文件",
    en: "Import LUT File",
  },
  lut_library_search_placeholder: {
    zh: "搜索名称、品牌、类型、颜色模式…",
    en: "Search names, brands, types, color modes…",
  },
  lut_library_loading: {
    zh: "正在加载本地 LUT...",
    en: "Loading local LUTs...",
  },
  lut_library_upload_success: {
    zh: "LUT 已导入本地库。",
    en: "LUT imported into the local library.",
  },
  lut_library_upload_failed: {
    zh: "LUT 导入失败",
    en: "LUT import failed",
  },
  lut_library_group_count: {
    zh: "{count} 个 LUT",
    en: "{count} LUTs",
  },
  lut_library_path_label: {
    zh: "路径",
    en: "Path",
  },
  lut_library_details_btn: {
    zh: "查看详情",
    en: "View Details",
  },
  lut_library_inventory_summary: { zh: "{count}个 LUT · {brands}个品牌", en: "{count} LUTs · {brands} brands" },
  lut_library_analyze_btn: { zh: "查看完整 LUT 分析", en: "Open full LUT analysis" },
};
