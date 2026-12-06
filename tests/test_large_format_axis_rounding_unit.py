"""Raster cache boundaries share the vector export's physical tile count."""

from api.routers.converter.generate import _cache_axis_boundaries, _raster_tile_axis


def test_cached_raster_boundaries_do_not_reject_a_float_phantom_tile() -> None:
    total = 2999.9999999999955
    tiles = _raster_tile_axis(total, 499.9999999999992, 600)
    cache = _cache_axis_boundaries(tiles, total, 300)
    assert [0, *(end for _, _, _, end in tiles)] == [0, 100, 200, 300, 400, 500, 600]
    assert cache == [0, 50, 100, 150, 200, 250, 300]


def test_raster_tiles_cover_source_at_pixel_resolution() -> None:
    from PIL import Image

    for width, height, total_w, total_h, tile_w, tile_h in (
        (720, 1280, 148, 263.1, 150, 263),
        (2, 37, 120, 370, 10, 51),
        (101, 1, 999, 10, 50, 3),
    ):
        source = Image.frombytes("L", (width, height), bytes(i % 251 for i in range(width * height)))
        result = Image.new("L", source.size)
        xs = _raster_tile_axis(total_w, tile_w, width)
        ys = _raster_tile_axis(total_h, tile_h, height)
        assert len(xs) <= width and len(ys) <= height
        assert xs[0][0] == ys[0][0] == 0
        assert xs[-1][1] == total_w and ys[-1][1] == total_h
        area = 0
        for _, _, x0, x1 in xs:
            for _, _, y0, y1 in ys:
                assert 0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height
                tile = source.crop((x0, y0, x1, y1))
                result.paste(tile, (x0, y0))
                area += tile.width * tile.height
        assert area == width * height
        assert result.tobytes() == source.tobytes()
