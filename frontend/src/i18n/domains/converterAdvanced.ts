import type { TranslationEntry } from "../translations";

export const converterAdvancedTranslations: Record<string, TranslationEntry> = {
  fridge_magnet_enable: {
    zh: "启用冰箱贴磁铁槽",
    en: "Enable Fridge Magnet Mode",
  },
  fridge_magnet_mode_hint: {
    zh: "冰箱贴模式会强制切换为单面结构，并禁用拼图、大画幅和挂件环。",
    en: "Fridge magnet mode forces single-sided structure and disables puzzle, large-format, and keychain loop modes.",
  },
  fridge_magnet_mode_active_status: {
    zh: "拼图、大画幅和挂件环已禁用。",
    en: "Puzzle, large-format, and keychain loop modes are disabled.",
  },
  fridge_magnet_loop_disabled_status: {
    zh: "冰箱贴模式下，挂件环不可用。",
    en: "The keychain loop is unavailable in fridge magnet mode.",
  },
  fridge_magnet_summary_structure: {
    zh: "当前结构",
    en: "Structure",
  },
  fridge_magnet_summary_spacer: {
    zh: "当前底板厚度",
    en: "Spacer Thickness",
  },
  fridge_magnet_add: {
    zh: "添加磁铁",
    en: "Add Magnet",
  },
  fridge_magnet_reset_layout: {
    zh: "自动布局",
    en: "Auto Layout",
  },
  fridge_magnet_remove_selected: {
    zh: "删除当前磁铁",
    en: "Remove Selected",
  },
  fridge_magnet_list_title: {
    zh: "磁铁列表",
    en: "Magnet List",
  },
  fridge_magnet_item_label: {
    zh: "磁铁 {index}",
    en: "Magnet {index}",
  },
  fridge_magnet_empty_state: {
    zh: "当前没有磁铁槽，请先添加一个磁铁。",
    en: "No magnet cavities are configured yet. Add a magnet first.",
  },
  fridge_magnet_select_hint: {
    zh: "从上方列表选择一个磁铁以编辑尺寸和位置。",
    en: "Select a magnet above to edit its size and position.",
  },
  fridge_magnet_clear_selection: {
    zh: "清除选中",
    en: "Clear Selection",
  },
  fridge_magnet_shape: {
    zh: "形状",
    en: "Shape",
  },
  fridge_magnet_shape_round: {
    zh: "圆形",
    en: "Round",
  },
  fridge_magnet_shape_rect: {
    zh: "矩形",
    en: "Rectangular",
  },
  fridge_magnet_preset_custom: {
    zh: "自定义",
    en: "Custom",
  },
  fridge_magnet_diameter: {
    zh: "直径",
    en: "Diameter",
  },
  fridge_magnet_width: {
    zh: "宽度",
    en: "Width",
  },
  fridge_magnet_height: {
    zh: "高度",
    en: "Height",
  },
  fridge_magnet_thickness: {
    zh: "厚度",
    en: "Thickness",
  },
  fridge_magnet_center_x: {
    zh: "中心 X",
    en: "Center X",
  },
  fridge_magnet_center_y: {
    zh: "中心 Y",
    en: "Center Y",
  },
  puzzle_enable_hint: {
    zh: "把作品拆分成可以分别打印、最后再拼合的拼图片。",
    en: "Splits the design into pieces that can be printed separately and assembled afterward.",
  },
  puzzle_batch_disabled_hint: {
    zh: "批量模式下暂不支持拼图模式。",
    en: "Puzzle mode is unavailable while batch mode is active.",
  },
  puzzle_style_regular: {
    zh: "规则拼图",
    en: "Regular Puzzle",
  },
  puzzle_style_irregular: {
    zh: "不规则拼图",
    en: "Irregular Puzzle",
  },
  puzzle_sizing_piece_size: {
    zh: "按块尺寸",
    en: "By Piece Size",
  },
  puzzle_sizing_grid: {
    zh: "按行列",
    en: "By Grid",
  },
  puzzle_sizing_piece_count: {
    zh: "按总片数",
    en: "By Piece Count",
  },
  puzzle_piece_width: {
    zh: "平均块宽",
    en: "Average Piece Width",
  },
  puzzle_piece_height: {
    zh: "平均块高",
    en: "Average Piece Height",
  },
  puzzle_target_piece_count: {
    zh: "目标片数",
    en: "Target Piece Count",
  },
  puzzle_connector_style: {
    zh: "连接器风格",
    en: "Connector Style",
  },
  puzzle_connector_classic: {
    zh: "经典风格",
    en: "Classic",
  },
  puzzle_connector_easy_cut: {
    zh: "易切割风格",
    en: "Easy Cut",
  },
  puzzle_labels: {
    zh: "显示编号",
    en: "Show Piece Labels",
  },
  puzzle_engrave_back_labels: {
    zh: "背面刻号",
    en: "Engrave Back Labels",
  },
  puzzle_back_engrave_unavailable_hint: {
    zh: "背面刻号尚未写入导出几何，当前版本暂不可用。",
    en: "Back-label engraving is not embedded into exported geometry yet, so it is disabled for now.",
  },
  puzzle_irregularity_strength: {
    zh: "不规则强度",
    en: "Irregularity Strength",
  },
  puzzle_min_neck_width: {
    zh: "最小脖颈宽度",
    en: "Minimum Neck Width",
  },
  puzzle_summary_grid: {
    zh: "解析网格",
    en: "Resolved Grid",
  },
  puzzle_summary_requested_grid: {
    zh: "目标网格",
    en: "Requested Grid",
  },
  puzzle_summary_requested_piece_count: {
    zh: "目标片数",
    en: "Requested Piece Count",
  },
  puzzle_summary_piece_count: {
    zh: "最终片数",
    en: "Resolved Piece Count",
  },
  puzzle_summary_piece_size: {
    zh: "平均块尺寸",
    en: "Derived Piece Size",
  },
  puzzle_warnings: {
    zh: "几何警告",
    en: "Geometry Warnings",
  },
  puzzle_loop_disabled_hint: {
    zh: "拼图模式开启时，挂件环会被禁用。",
    en: "Keychain Loop is disabled while puzzle mode is enabled.",
  },
  large_format_loop_disabled_hint: {
    zh: "大画幅分块模式下不支持挂件环。",
    en: "Large-format tiling does not support keychain loops.",
  },
  relief_enable: {
    zh: "启用浮雕",
    en: "Enable Relief",
  },
  relief_enable_hint: {
    zh: "根据图片明暗或高度图，让平面作品产生高低起伏。",
    en: "Uses image brightness or a heightmap to add raised and recessed detail to a flat design.",
  },
  relief_vector_unsupported_mode: {
    zh: "原生 SVG 浮雕目前仅支持非五色扩展的单面模式。",
    en: "Native SVG relief currently supports only single-sided, non-5-Color Extended mode.",
  },
  relief_max_height: {
    zh: "最大高度",
    en: "Max Height",
  },
  relief_max_height_hint: {
    zh: "浮雕模型最高点的高度（毫米）。值越大浮雕凸起越高，值越小浮雕越浅。",
    en: "The height of the tallest point of the relief model (in mm). Larger values produce taller relief, smaller values produce shallower relief.",
  },
  relief_auto_height_mode: {
    zh: "自动高度模式",
    en: "Auto Height Mode",
  },
  relief_darker_higher: {
    zh: "深色凸起",
    en: "Darker Higher",
  },
  relief_lighter_higher: {
    zh: "浅色凸起",
    en: "Lighter Higher",
  },
  relief_use_heightmap: {
    zh: "根据高度图",
    en: "Use Heightmap",
  },
  relief_heightmap_label: {
    zh: "高度图",
    en: "Heightmap",
  },
  relief_file_selected: {
    zh: "已选择",
    en: "Selected",
  },
  outline_enable: {
    zh: "启用外轮廓",
    en: "Enable Outer Outline",
  },
  outline_enable_hint: {
    zh: "沿作品外缘生成可调宽度的边框。旧预览仅显示近似轮廓。",
    en: "Adds an adjustable outside border. Older previews show an approximate outline.",
  },
  inner_outline_enable: {
    zh: "启用内轮廓",
    en: "Enable Inner Outline",
  },
  inner_outline_enable_hint: {
    zh: "沿封闭孔洞内侧描边。孔内的小块也会扩展，较窄的孔洞可能闭合。",
    en: "Expands into enclosed holes, including around islands. Narrow holes may close.",
  },
  inner_outline_width_label: {
    zh: "内轮廓宽度",
    en: "Inner Outline Width",
  },
  outline_through_backing_label: {
    zh: "外轮廓贯穿底板",
    en: "Extend Outline Through Backing",
  },
  outline_through_off: {
    zh: "底板延伸到外缘，侧面可见底板颜色。",
    en: "The backing extends to the edge. Its color is visible on the sides.",
  },
  outline_through_on: {
    zh: "侧面保持整圈轮廓色。使用不同耗材时，底板每层可能需要换料。",
    en: "The outline covers the entire sidewall. Different filaments may require a swap on every backing layer.",
  },
  outline_through_relief: {
    zh: "不同高度的彩层可能在侧面形成多段色带。",
    en: "Color layers at different heights may form several bands on the sides.",
  },
  outline_width_hint: {
    zh: "外描边线条的宽度（毫米）。值越大轮廓线越粗，值越小轮廓线越细。",
    en: "Width of the outline stroke (in mm). Larger values produce thicker lines, smaller values produce thinner lines.",
  },
  outline_enable_unsupported_alpha_unavailable: {
    zh: "无法在透明通道不可用的素材上启用外轮廓",
    en: "Outline unavailable when image has no usable alpha channel",
  },
  outline_enable_unsupported_subscription_combo: {
    zh: "当前组合暂不支持外轮廓",
    en: "Outline temporarily unavailable for this configuration",
  },
  cloisonne_enable: {
    zh: "启用掐丝珐琅",
    en: "Enable Cloisonné",
  },
  cloisonne_enable_hint: {
    zh: "将主轮廓、线稿或 SVG 路径立成直插底板的凸起金丝，支持多色直打填釉或留空槽手工滴胶（启用后会关闭浮雕与 SVG 补洞）。",
    en: "Raises structural contours, line art, or SVG paths into full-depth gold walls for multi-color printed enamel or hollow resin filling (disables relief and SVG hole compensation).",
  },
  cloisonne_wire_source_hint: {
    zh: "决定金丝按什么规律走线。普通插画和照片推荐「结构轮廓」，黑白线稿选「线稿中心」，上传 SVG 时可选「原生 SVG」。",
    en: "Controls how gold wire paths are extracted. Use Structural for illustrations and photos, Line Art for ink drawings, or Native SVG for uploaded SVG files.",
  },
  cloisonne_wire_source_structural: {
    zh: "结构轮廓",
    en: "Structural",
  },
  cloisonne_wire_source_lineart: {
    zh: "线稿中心",
    en: "Line Art",
  },
  cloisonne_wire_source_svg: {
    zh: "原生 SVG",
    en: "Native SVG",
  },
  cloisonne_wire_source_custom: { zh: "自定义掐丝图", en: "Custom Map" },
  cloisonne_wire_source_desc_custom: { zh: "用单独上传的线稿布丝，釉色取自主图。", en: "Use a separate drawing for the wire and the artwork for the enamel." },
  cloisonne_wire_source_desc_custom_empty: {
    zh: "用单独上传的线稿布丝，空槽滴胶仅打印白底板与金色围堰。",
    en: "Use a separate drawing for the wire; Hollow mode prints only the white base and gold walls.",
  },
  wire_map_image: { zh: "上传掐丝图", en: "Wire Map Image" },
  wire_map_invert_hint: { zh: "默认沿深色线条布丝。黑底白线的图请开启反色。", en: "Use this for white lines on a dark background." },
  wire_map_pending: { zh: "已选择文件，预览主图后会自动上传。", en: "File selected. Preview the artwork to upload it." },
  wire_map_uploading: { zh: "正在上传掐丝图…", en: "Uploading wire map…" },
  cloisonne_wire_source_palette: {
    zh: "传统色区",
    en: "Color Regions",
  },
  cloisonne_wire_source_desc_structural: {
    zh: "仅沿主结构大轮廓起金丝，保留脸部和渐变内部平滑过渡。",
    en: "Places gold wire along major structural outlines while keeping faces and gradients unbroken.",
  },
  cloisonne_wire_source_desc_lineart: {
    zh: "提取白底或彩底暗墨笔画中心线起丝，避免双边套描。",
    en: "Traces dark ink stroke centerlines on white or colored drawings without double walls.",
  },
  cloisonne_wire_source_desc_svg: {
    zh: "直接按上传的 SVG 闭合边界与开放描边起丝。",
    en: "Builds gold walls directly from the uploaded SVG's shapes, holes, and open strokes.",
  },
  cloisonne_wire_source_desc_palette: {
    zh: "沿全部量化色块共享边起丝，适合平涂徽章或传统色块画。",
    en: "Traces every shared quantized color boundary; best for flat badges and poster art.",
  },
  cloisonne_fill_mode_hint: {
    zh: "「多色直打」连同彩色釉面一次打完；「空槽滴胶」只打底板与高金丝空槽，适合手工点彩砂或滴胶。",
    en: "Printed builds full multi-color enamel alongside the gold walls; Hollow prints only the base and raised gold cells for resin or sand inlay.",
  },
  cloisonne_fill_mode_printed: {
    zh: "多色直打",
    en: "Printed",
  },
  cloisonne_fill_mode_empty: {
    zh: "空槽滴胶",
    en: "Hollow",
  },
  cloisonne_enamel_mode_hint: {
    zh: "「自动匹配」在结构/线稿/SVG 模式下保留釉室内多色光学混色，在传统色区下用单室平涂；也可手动指定。",
    en: "Auto keeps multi-layer optical mixing inside cells for Structural, Line Art, and SVG modes, and uses flat fills for Color Regions.",
  },
  cloisonne_enamel_mode_auto: {
    zh: "自动匹配",
    en: "Auto",
  },
  cloisonne_enamel_mode_optical: {
    zh: "光学混色",
    en: "Optical",
  },
  cloisonne_enamel_mode_flat: {
    zh: "单室平涂",
    en: "Flat Fill",
  },
  cloisonne_wire_profile_hint: {
    zh: "「斜肩光带」在丝冠做双斜角以增强丝绸金反光；「平顶丝壁」保留等宽平顶截面。",
    en: "Beveled shapes a dual-chamfered crown to catch light on silk gold filament; Flat Top keeps a uniform rectangular wall.",
  },
  cloisonne_wire_profile_bevel: {
    zh: "斜肩光带",
    en: "Beveled",
  },
  cloisonne_wire_profile_flat: {
    zh: "平顶丝壁",
    en: "Flat Top",
  },
  cloisonne_wire_width_hint: {
    zh: "拖动线宽可自定义金丝。点击恢复工艺推荐可随喷嘴与截面自动调整。",
    en: "Adjust the width to customize the wire. Select Match process to follow the nozzle and profile.",
  },
  cloisonne_classic: { zh: "经典墙 (Classic)", en: "Classic walls" },
  cloisonne_arachne: { zh: "A 墙 (Arachne)", en: "Arachne walls" },
  cloisonne_process_spec: { zh: "{nozzle} mm 喷嘴 · {layer} mm 层高", en: "{nozzle} mm nozzle · {layer} mm layer" },
  cloisonne_auto_match: { zh: "自动匹配", en: "Auto" },
  cloisonne_match_process: { zh: "恢复工艺推荐", en: "Match process" },
  cloisonne_width_recommendation: { zh: "推荐 {width} mm", en: "Suggested {width} mm" },
  cloisonne_bevel_threshold: { zh: "斜面起效 > {width} mm", en: "Bevel > {width} mm" },
  cloisonne_bevel_flat_hint: { zh: "当前宽度将打印为平顶。", en: "This width prints with a flat top." },
  cloisonne_wall_floor: { zh: "实际单墙至少 {width} mm。", en: "Printed wall minimum is {width} mm." },
  cloisonne_one_layer: { zh: "1 层", en: "1 layer" },
  cloisonne_layers: { zh: "{n} 层", en: "{n} layers" },
  cloisonne_wire_width_too_narrow: {
    zh: "当前 {nozzle} mm 喷嘴下丝宽过细，至少需调至 {min} mm 或换用更小喷嘴。",
    en: "Too narrow for a {nozzle} mm nozzle. Increase wire width to at least {min} mm or switch to a smaller nozzle.",
  },
  cloisonne_wire_height_hint: {
    zh: "高出釉面或底板的凸起高度（mm），导出时会自动取整到最近的打印层高。",
    en: "Gold wire protrusion above the enamel or base (mm), snapped to the nearest print layer height on export.",
  },
  cloisonne_preview_note: {
    zh: "快速预览示意丝路。生成后可查看成品网格、金丝高光与模拟釉色。",
    en: "Quick preview sketches the wire paths. Generate to see the finished mesh, gold highlights and simulated enamel.",
  },
  coating_enable: {
    zh: "启用透明镀层",
    en: "Enable Transparent Coating",
  },
  coating_disabled_model_surface: {
    zh: "模型贴图不支持透明镀层。关闭模型贴图后即可使用。",
    en: "Model texture mode does not support transparent coating. Turn off Model texture to use it.",
  },
  coating_enable_hint: {
    zh: "在作品表面增加透明耗材保护层。材质跟随模型耗材，混合材质默认使用 PLA。",
    en: "Adds a protective layer for transparent filament. Follows the model material type; mixed types default to PLA.",
  },
  coating_face_up_hint: {
    zh: "观看面朝上打印。切片器用浅灰色表示透明涂层槽，请装入透明耗材。",
    en: "The viewing face prints upwards. The slicer shows the clear coating slot in light gray. Load transparent filament.",
  },
  coating_height_hint: {
    zh: "透明镀层覆盖层的高度（毫米）。值越大镀层凸起越高，表面越光滑。",
    en: "Height of the transparent coating layer (in mm). Larger values produce taller coating protrusion and a smoother surface.",
  },
  loop_enable: {
    zh: "添加挂件环",
    en: "Add Keychain Loop",
  },
  loop_enable_hint: {
    zh: "在作品边缘增加一个可调整尺寸和位置的挂环。",
    en: "Adds a loop whose size and position can be adjusted for a keychain or lanyard.",
  },
  loop_width_hint: {
    zh: "挂件环的水平宽度（毫米）。值越大环越宽。",
    en: "Horizontal width of the keychain loop (in mm). Larger values produce a wider loop.",
  },
  loop_length_hint: {
    zh: "挂件环的垂直长度（毫米）。值越大环越长。",
    en: "Vertical length of the keychain loop (in mm). Larger values produce a longer loop.",
  },
  loop_hole_diameter: {
    zh: "环孔直径",
    en: "Loop Hole Diameter",
  },
  loop_hole_diameter_hint: {
    zh: "挂件环内孔的直径（毫米）。需确保钥匙扣或挂绳能穿过。",
    en: "Diameter of the inner hole (in mm). Must be large enough for a keychain or lanyard to pass through.",
  },
  loop_angle_hint: {
    zh: "挂件环绕附着点旋转。从上方看，0° 朝向图案顶部，正值逆时针旋转。",
    en: "The loop rotates around its attachment point. Viewed from above, 0° points toward the top of the artwork and positive angles turn counterclockwise.",
  },
  loop_offset_x_hint: {
    zh: "挂件环相对预设位置的水平偏移（毫米）。正值向右，负值向左。",
    en: "Horizontal offset from the preset position (in mm). Positive moves right, negative moves left.",
  },
  loop_offset_y_hint: {
    zh: "挂件环相对预设位置的垂直偏移（毫米）。正值向上，负值向下。",
    en: "Vertical offset from the preset position (in mm). Positive moves up, negative moves down.",
  },
  gradient_groups_title: {
    zh: "渐变分组（海带纹）",
    en: "Gradient groups (banding)",
  },
  gradient_groups_hint: {
    zh: "发现 {count} 条平滑渐变被切成多个耗材色。点击「选中整组」可一次性选中组内所有颜色，再配合上方的拾色器换成同一个目标色。",
    en: "Detected {count} smooth gradients split across multiple material colors. Click Select all to multi-select the whole group, then use the picker above to replace them with a single target color.",
  },
  gradient_groups_loading: {
    zh: "正在读取渐变分组...",
    en: "Loading gradient groups...",
  },
  gradient_groups_error: {
    zh: "读取失败：{message}",
    en: "Failed: {message}",
  },
  gradient_groups_select_group: {
    zh: "选中整组",
    en: "Select all",
  },
  gradient_groups_select_region: {
    zh: "选中区域",
    en: "Select region",
  },
  gradient_groups_view_highlight: {
    zh: "查看高亮图",
    en: "View highlight",
  },
  gradient_groups_view_highlight_group_title: {
    zh: "第 {index} 组 高亮预览",
    en: "Group #{index} highlight preview",
  },
  gradient_groups_view_highlight_region_title: {
    zh: "第 {group} 组 · 区域 {region} 高亮预览",
    en: "Group #{group} · region #{region} highlight preview",
  },
  gradient_groups_view_highlight_loading: {
    zh: "生成高亮图中…",
    en: "Generating highlight…",
  },
  gradient_groups_view_highlight_error: {
    zh: "生成高亮图失败：{message}",
    en: "Failed to generate highlight: {message}",
  },
  gradient_groups_view_highlight_close: {
    zh: "关闭",
    en: "Close",
  },
  gradient_groups_expand_regions: {
    zh: "展开区域（{count}）",
    en: "Expand regions ({count})",
  },
  gradient_groups_collapse_regions: {
    zh: "收起区域",
    en: "Collapse regions",
  },
  gradient_groups_materials_count: {
    zh: "{count} 种颜色",
    en: "{count} colors",
  },
  gradient_groups_pixels_count: {
    zh: "{count} 像素",
    en: "{count} px",
  },
  gradient_groups_region_label: {
    zh: "区域 {index}",
    en: "Region {index}",
  },
  gradient_groups_auto_banner: {
    zh: "已开启自动合并渐变色，可在预览按钮下方关闭；已有合并可撤销。",
    en: "Automatic gradient merging is enabled. Turn it off below Preview; applied merges can be undone.",
  },
  gradient_groups_apply_now: {
    zh: "一键去除海带纹",
    en: "Flatten all gradients",
  },
  gradient_groups_flatten_group: {
    zh: "去海带纹",
    en: "Flatten",
  },
  gradient_groups_flatten_region: {
    zh: "去海带纹",
    en: "Flatten",
  },
  gradient_groups_merge_flatten: {
    zh: "合并去海带纹 ({count})",
    en: "Merge flatten ({count})",
  },
  gradient_groups_merge_checkbox_label: {
    zh: "勾选区域 {index} 加入合并",
    en: "Select region {index} for merge",
  },
  gradient_groups_requantize: {
    zh: "二次量化 ({count})",
    en: "Re-quantize ({count})",
  },
  gradient_groups_requantize_region: {
    zh: "二次量化",
    en: "Re-quantize",
  },
  gradient_groups_batch_requantize: {
    zh: "批量二次量化 ({count})",
    en: "Batch re-quantize ({count})",
  },
  gradient_groups_batch_requantize_empty: {
    zh: "请先勾选至少一个区域",
    en: "Select at least one region first",
  },
  gradient_groups_requantize_dialog_multi_group: {
    zh: "多组",
    en: "multiple",
  },
  gradient_groups_requantize_dialog_title: {
    zh: "区域二次量化",
    en: "Region re-quantization",
  },
  gradient_groups_requantize_dialog_description: {
    zh: "为分组 {group} 中勾选的 {count} 个区域分别重新量化，随后用材料求解器重新匹配。保留低频渐变，消除条纹。",
    en: "Re-quantize {count} selected region(s) in group {group} with a dedicated palette each, then re-match via the material solver. Keeps low-frequency gradients while collapsing kelp banding.",
  },
  gradient_groups_requantize_dialog_slider_label: {
    zh: "每个区域的量化色数",
    en: "Per-region quantize colour count",
  },
  gradient_groups_requantize_dialog_hint: {
    zh: "范围 {min}-{max}；值越大保留的色阶越多，越小越接近直接平坦化。",
    en: "Range {min}-{max}; larger keeps more gradient detail, smaller approximates flatten.",
  },
  gradient_groups_requantize_dialog_cancel: {
    zh: "取消",
    en: "Cancel",
  },
  gradient_groups_requantize_dialog_submit: {
    zh: "开始量化",
    en: "Re-quantize",
  },
  gradient_groups_requantize_dialog_submitting: {
    zh: "处理中...",
    en: "Working...",
  },
};
