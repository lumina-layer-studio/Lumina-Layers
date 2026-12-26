import type { TranslationEntry } from "../translations";

export const materialsTranslations: Record<string, TranslationEntry> = {
  measure_backings: { zh: "黑白背板快照", en: "Backing snapshots" },
  measure_refresh: { zh: "刷新记录", en: "Refresh records" },
  measure_create: { zh: "新建一对黑白背板", en: "Create a backing pair" },
  measure_white: { zh: "白背板", en: "White backing" },
  measure_black: { zh: "黑背板", en: "Black backing" },
  measure_anchor: { zh: "{thickness} mm 裸板锚点", en: "{thickness} mm bare reference" },
  measure_draft: { zh: "单侧草稿", en: "Single-side draft" },
  measure_pair: { zh: "已配对", en: "Paired" },
  measure_reflectance: { zh: "反射率", en: "Reflectance" },
  measure_channels: { zh: "{count} 个通道", en: "Channels · {count}" },
  measure_observations: { zh: "{count} 次观测", en: "Observations · {count}" },
  measure_again_white: { zh: "复测白背板", en: "Remeasure white backing" },
  measure_again_black: { zh: "复测黑背板", en: "Remeasure black backing" },
  measure_material: { zh: "用原背板复测耗材", en: "Remeasure with original backings" },
  measure_inbox: { zh: "测量收件箱", en: "Measurement inbox" },
  measure_unassigned: { zh: "未归槽", en: "Unassigned" },
  measure_raw: { zh: "原始数据已归档", en: "Raw data archived" },
  measure_conflicts: { zh: "测量冲突", en: "Conflicts" },
  measure_conflict_id: { zh: "冲突 ID", en: "Conflict ID" },
  measure_import_conflict: { zh: "背板导入冲突", en: "Backing import conflict" },
  measure_validations: { zh: "多层配方实测验证", en: "Multilayer recipe validations" },
  measure_validation_hint: { zh: "验证样片单独保存，不参与标定拟合。", en: "Validation samples are stored separately and excluded from calibration fits." },
  measure_layers: { zh: "层结构（自下而上）", en: "Layers, bottom to top" },
  measure_thickness: { zh: "{value} mm", en: "{value} mm" },
  measure_substrate: { zh: "底材", en: "Substrate" },
  measure_lab: { zh: "实测 Lab", en: "Measured Lab" },
  measure_prediction: { zh: "预测 Lab", en: "Predicted Lab" },
  measure_native_prediction: { zh: "原生通道预测", en: "Native channel prediction" },
  measure_native_residuals: { zh: "原生通道残差", en: "Native channel residuals" },
  measure_model: { zh: "模型版本", en: "Model version" },
  measure_method: { zh: "色差公式", en: "Color difference formula" },
  measure_delta: { zh: "ΔE", en: "ΔE" },
  measure_pending: { zh: "待计算", en: "Pending calculation" },
  measure_empty: { zh: "暂无记录", en: "No records yet" },
  measure_read_failed: { zh: "无法读取本地记录，请检查本地服务后刷新。", en: "Could not read records. Check the local service and refresh." },
  measure_no_plugin: { zh: "请去创意工坊安装或启用测色插件，再连接测色仪。", en: "Install or enable a colorimeter plugin in Workshop, then connect the meter." },
  measure_send_failed: { zh: "任务未能送达，请在创意工坊检查测色插件和设备连接后重试。", en: "Could not send the job. Check the plugin and device in Workshop and try again." },
  measure_sent: { zh: "测量任务已送达，请在创意工坊的测色插件中继续。", en: "Job sent. Continue in the colorimeter plugin in Workshop." },
  palette_empty: {
    zh: "暂无颜色，请先生成预览。",
    en: "No colors yet. Generate a preview first.",
  },
  basic_material_picker_summary_more: {
    zh: "另有 {count} 种",
    en: "{count} more",
  },
  mat_gradient_library_select_all_btn: {
    zh: "全选耗材",
    en: "Select All",
  },
  mat_gradient_library_clear_selection_btn: {
    zh: "清空选择",
    en: "Clear Selection",
  },
  mat_gradient_library_import_btn: {
    zh: "导入耗材 ZIP",
    en: "Import Material ZIP",
  },
  mat_gradient_library_export_btn: {
    zh: "导出所选耗材",
    en: "Export Selected",
  },
  mat_gradient_library_import_hint: {
    zh: "可一次选择多个 ZIP；导出文件也可再次批量导入。",
    en: "You can choose multiple ZIP files at once, and exported bundles can be imported again in bulk.",
  },
  mat_sync_official_badge: {
    zh: "官方",
    en: "Official",
  },
  mat_gradient_library_selection_summary: {
    zh: "已选择 {selected} / {total} 个耗材",
    en: "Selected {selected} / {total} materials",
  },
  mat_gradient_library_refresh_btn: {
    zh: "刷新耗材库",
    en: "Refresh Library",
  },
  mat_gradient_library_load_failed: {
    zh: "加载耗材库失败",
    en: "Failed to load material library",
  },
  mat_gradient_library_updated_at_label: {
    zh: "最近更新",
    en: "Last Updated",
  },
  mat_gradient_library_created_at_label: {
    zh: "创建时间",
    en: "Created",
  },
  mat_gradient_library_usage_count_label: {
    zh: "使用次数",
    en: "Usage Count",
  },
  mat_gradient_library_usage_last_used: {
    zh: "最近使用：{when}",
    en: "Last used: {when}",
  },
  mat_gradient_library_fit_error_label: {
    zh: "拟合误差",
    en: "Fit Error",
  },
  mat_gradient_library_card_self_calibrated: {
    zh: "自测校准",
    en: "Self-calibrated",
  },
  mat_gradient_library_details: {
    zh: "详细信息",
    en: "Details",
  },
  mat_gradient_library_type_missing: { zh: "类型未填写", en: "Type not specified" },
  mat_gradient_library_usage: { zh: "使用记录", en: "Usage" },
  mat_gradient_library_selection_start: { zh: "选择耗材", en: "Select materials" },
  mat_gradient_library_search: { zh: "搜索耗材名称、品牌、类型…", en: "Search materials, brands, types…" },
  mat_gradient_library_inventory_summary: { zh: "{count}种耗材 · {brands}个品牌", en: "{count} materials · {brands} brands" },
  mat_gradient_library_search_empty: { zh: "没有找到匹配的耗材，试试其他关键词。", en: "No matching materials. Try another search." },
  mat_gradient_library_selection_done: { zh: "完成选择", en: "Done selecting" },
  mat_gradient_library_edit_btn: {
    zh: "编辑信息",
    en: "Edit Details",
  },
  mat_gradient_library_edit_title: {
    zh: "编辑耗材信息",
    en: "Edit Material Details",
  },
  mat_gradient_library_edit_desc: {
    zh: "你正在编辑目录 {directoryName} 的显示名称、品牌与颜色。",
    en: "You are editing the display name, brand and color for directory {directoryName}.",
  },
  mat_gradient_library_edit_color_label: {
    zh: "显示颜色",
    en: "Display Color",
  },
  mat_gradient_library_edit_color_hex_placeholder: {
    zh: "#RRGGBB 色号",
    en: "#RRGGBB hex",
  },
  mat_gradient_library_edit_color_invalid_hex: {
    zh: "色号必须是 #RGB 或 #RRGGBB 格式",
    en: "Color must be #RGB or #RRGGBB format",
  },
  mat_gradient_library_edit_color_hint: {
    zh: "可使用颜色选择器或直接输入色号；修改后会替换测量得到的显示颜色。",
    en: "Use the picker or enter a hex code; this overrides the measured display color.",
  },
  mat_gradient_library_edit_cancel_btn: {
    zh: "取消",
    en: "Cancel",
  },
  mat_gradient_library_edit_save_btn: {
    zh: "保存修改",
    en: "Save Changes",
  },
  mat_gradient_library_edit_success: {
    zh: "耗材信息已更新。",
    en: "Material details updated.",
  },
  mat_gradient_library_edit_failed: {
    zh: "更新耗材信息失败",
    en: "Failed to update material details",
  },
  mat_gradient_library_reverify_btn: {
    zh: "再次验证",
    en: "Re-Verify",
  },
  mat_gradient_library_delete_btn: {
    zh: "删除耗材",
    en: "Delete Material",
  },
  mat_gradient_library_delete_confirm: {
    zh: "确认删除这份耗材「{materialName}」？\n目录：{directoryName}\n最近更新：{updatedAt}\n此操作只删除当前服务器上的这份本地耗材档案，且不可撤销。",
    en: 'Delete this material copy "{materialName}"?\nDirectory: {directoryName}\nLast updated: {updatedAt}\nThis only deletes this local material archive on the current server and cannot be undone.',
  },
  mat_gradient_library_delete_success: {
    zh: "耗材已删除。",
    en: "Material deleted.",
  },
  mat_gradient_library_delete_failed: {
    zh: "删除耗材失败",
    en: "Failed to delete material",
  },
  mat_gradient_library_export_requires_selection: {
    zh: "请先至少选择一个耗材再导出。",
    en: "Select at least one material before exporting.",
  },
  mat_gradient_library_export_success: {
    zh: "已导出所选耗材。",
    en: "Selected materials exported.",
  },
  mat_gradient_library_export_failed: {
    zh: "导出耗材失败",
    en: "Failed to export materials",
  },
  mat_gradient_library_import_success: {
    zh: "耗材导入完成。",
    en: "Materials imported.",
  },
  mat_gradient_library_show_history_btn: {
    zh: "展开验证历史",
    en: "Show Verification History",
  },
  mat_gradient_library_history_title: {
    zh: "验证历史",
    en: "Verification History",
  },
  mat_gradient_library_history_empty: {
    zh: "当前还没有可展示的验证历史摘要。",
    en: "No verification history summary is available yet.",
  },
  mat_gradient_library_history_run_label: {
    zh: "第 {index} 次验证",
    en: "Run {index}",
  },
  mat_gradient_library_history_time_label: {
    zh: "验证时间",
    en: "Verified At",
  },
  mat_gradient_library_history_color_label: {
    zh: "估算颜色",
    en: "Estimated Color",
  },
  mat_gradient_library_history_rmse_label: {
    zh: "线性 RMSE",
    en: "Linear RMSE",
  },
  mat_gradient_library_history_e_label: {
    zh: "E 参数",
    en: "E Parameters",
  },
  mat_gradient_library_history_k_label: {
    zh: "k 参数",
    en: "k Parameters",
  },
  mat_gradient_library_history_white_c0_label: {
    zh: "白底 C0",
    en: "White C0",
  },
  mat_gradient_library_history_black_c0_label: {
    zh: "黑底 C0",
    en: "Black C0",
  },
  mat_gradient_library_history_orientation_label: {
    zh: "识别方向",
    en: "Detected Orientation",
  },
  mat_gradient_library_history_orientation_value: {
    zh: "白底 {white} / 黑底 {black}",
    en: "White {white} / Black {black}",
  },
  material_recipe_title: {
    zh: "耗材配方查询",
    en: "Material Recipe Query",
  },
  material_recipe_desc: {
    zh: "从耗材库中按观赏面朝基底的顺序选择多层耗材，使用 Beer-Lambert 正向模型直接预测叠层颜色，不依赖任何 LUT。层数不受 5 层限制。",
    en: "Pick materials from the library from the viewing face toward the substrate; the Beer-Lambert forward model predicts the stacked color directly, without any LUT. Layer count is not capped at 5.",
  },
  material_recipe_layers_heading: {
    zh: "配方层（观赏面 → 基底）",
    en: "Recipe layers (viewing face → substrate)",
  },
  material_recipe_layers_empty: {
    zh: "尚未添加任何层。点击下方耗材以追加到靠近基底的一侧。",
    en: "No layers yet. Click a material below to append it toward the substrate side.",
  },
  material_recipe_visible_face: {
    zh: "观赏面",
    en: "Viewing face",
  },
  material_recipe_substrate_side: {
    zh: "基底侧",
    en: "Substrate side",
  },
  material_recipe_layers_count: {
    zh: "已选 {count} 层",
    en: "{count} layer(s)",
  },
  material_recipe_remove_layer: {
    zh: "移除该层",
    en: "Remove this layer",
  },
  material_recipe_clear: {
    zh: "清空",
    en: "Clear",
  },
  material_recipe_undo: {
    zh: "撤销最后一层",
    en: "Undo last layer",
  },
  material_recipe_reverse: {
    zh: "反序",
    en: "Reverse",
  },
  material_recipe_search_placeholder: {
    zh: "搜索耗材名 / 品牌 / 目录名",
    en: "Search material name / brand / directory",
  },
  material_recipe_search_empty: {
    zh: "未找到匹配的耗材",
    en: "No materials match the search",
  },
  material_recipe_search_clear: {
    zh: "清除搜索",
    en: "Clear search",
  },
  material_recipe_query: {
    zh: "计算混色",
    en: "Compute color",
  },
  material_recipe_query_loading: {
    zh: "计算中...",
    en: "Computing...",
  },
  material_recipe_substrate_label: {
    zh: "基底",
    en: "Substrate",
  },
  material_recipe_substrate_white: {
    zh: "白色基底",
    en: "White",
  },
  material_recipe_substrate_black: {
    zh: "黑色基底",
    en: "Black",
  },
  material_recipe_layer_height_label: {
    zh: "层厚 (mm)",
    en: "Layer height (mm)",
  },
  material_recipe_palette_heading: {
    zh: "耗材库",
    en: "Material library",
  },
  material_recipe_palette_empty: {
    zh: "耗材库为空，请先在「耗材库」或「梯度卡提取」页面建立耗材。",
    en: "Material library is empty. Use the Material Library or Gradient Extractor first to create materials.",
  },
  material_recipe_palette_loading: {
    zh: "加载耗材库...",
    en: "Loading material library...",
  },
  material_recipe_palette_load_failed: {
    zh: "加载耗材库失败",
    en: "Failed to load material library",
  },
  material_recipe_result_heading: {
    zh: "预测颜色",
    en: "Predicted color",
  },
  material_recipe_result_pending: {
    zh: "添加至少一层并点击「计算混色」即可查看预测结果。",
    en: "Add at least one layer then click \"Compute color\" to see the prediction.",
  },
  material_recipe_query_failed: {
    zh: "配方计算失败",
    en: "Recipe computation failed",
  },
  material_recipe_close_error: {
    zh: "关闭错误",
    en: "Close error",
  },
  material_recipe_result_rgb_value: {
    zh: "RGB {value}",
    en: "RGB {value}",
  },
  material_recipe_result_meta: {
    zh: "{count} 层 · {height} mm · {substrate}",
    en: "{count} layer(s) · {height} mm · {substrate}",
  },
  material_recipe_add_to_collection: {
    zh: "添加到队列",
    en: "Add to queue",
  },
  material_recipe_already_in_collection: {
    zh: "已在队列中",
    en: "Already in queue",
  },
  material_recipe_collection_title: {
    zh: "配方队列",
    en: "Recipe queue",
  },
  material_recipe_collection_count: {
    zh: "{count} 个配方",
    en: "{count} recipe(s)",
  },
  material_recipe_collection_empty: {
    zh: "队列为空。计算配方颜色后可添加到队列。",
    en: "Queue is empty. Compute a recipe color then add it to the queue.",
  },
  material_recipe_collection_clear: {
    zh: "清空队列",
    en: "Clear queue",
  },
  material_recipe_remove_from_collection: {
    zh: "移除",
    en: "Remove",
  },
  material_recipe_swatch_block_size: {
    zh: "色块尺寸",
    en: "Block size",
  },
  material_recipe_swatch_gap: {
    zh: "间距",
    en: "Gap",
  },
  material_recipe_swatch_cols: {
    zh: "列数",
    en: "Columns",
  },
  material_recipe_swatch_structure: {
    zh: "结构模式",
    en: "Structure mode",
  },
  material_recipe_swatch_single_sided: {
    zh: "单面",
    en: "Single-sided",
  },
  material_recipe_swatch_double_sided: {
    zh: "双面",
    en: "Double-sided",
  },
  material_recipe_generate_swatch: {
    zh: "生成验证色块",
    en: "Generate swatch",
  },
  material_recipe_generating_swatch: {
    zh: "生成中...",
    en: "Generating...",
  },
  material_recipe_download_swatch: {
    zh: "下载 3MF",
    en: "Download 3MF",
  },
  material_recipe_generate_swatch_failed: {
    zh: "色块生成失败",
    en: "Swatch generation failed",
  },
  material_recipe_download_swatch_failed: {
    zh: "色块下载失败",
    en: "Swatch download failed",
  },
  material_recipe_swatch_legend_alt: {
    zh: "色块图例",
    en: "Swatch legend",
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
};
