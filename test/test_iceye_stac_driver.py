import copy
import io
import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import yaml
from airs.core.models.model import (AssetFormat, ItemFormat, MimeType,
                                    ObservationType, ResourceType, Role,
                                    SensorType)
from extensions.aproc.proc.ingest.drivers.impl.iceye_stac import Driver

SAMPLE_SCENE_JSON = {
    "stac_version": "1.0.0",
    "id": "ICEYE_SPF4UB_20260826T211850Z_10395136_X58_SLEDF",
    "type": "Feature",
    "geometry": {
        "type": "Polygon",
        "coordinates": [[
            [2.983124465007969, 44.092321204600104, 0.0],
            [3.0013702667944377, 44.04929301287973, 0.0],
            [3.0610306401592515, 44.06242448804308, 0.0],
            [3.0428240371279047, 44.10546209085589, 0.0],
            [2.983124465007969, 44.092321204600104, 0.0],
        ]],
    },
    "bbox": [2.983124465007969, 44.04929301287973, 3.0610306401592515, 44.10546209085589],
    "properties": {
        "datetime": "2026-08-26T21:18:59Z",
        "created": "2026-09-02T16:51:42Z",
        "start_datetime": "2026-08-26T21:18:50.26Z",
        "end_datetime": "2026-08-26T21:19:08.081Z",
        "platform": "ICEYE-X58",
        "constellation": "ICEYE",
        "sar:instrument_mode": "spotlight",
        "sar:frequency_band": "X",
        "sar:center_frequency": 9.6,
        "sar:polarizations": ["vv"],
        "sar:observation_direction": "left",
        "sat:orbit_state": "ascending",
        "view:off_nadir": 40.262718,
        "view:incidence_angle": 44.327586,
        "processing:software": {"forge": "v1.6.0", "processor": "ICEYE_I_1.5.20"},
        "proj:code": "EPSG:4326",
        "proj:shape": [20000, 20000],
        "proj:centroid": {"lat": 44.0776, "lon": 3.0231},
    },
    "assets": {
        "grd-cog": {
            "href": "https://example.com/ICEYE_SPF4UB_20260826T211850Z_10395136_X58_SLEDF_GRD.tif",
            "type": "application/x-geotiff",
            "roles": ["data"],
        }
    },
}

SAMPLE_GRD_JSON = {
    "stac_version": "1.0.0",
    "id": "ICEYE_10395136_GRD-COG_09ce337b-eb49-5a6a-bb53-2a39c98c727e_1",
    "type": "Feature",
    "geometry": {
        "type": "Polygon",
        "coordinates": [[
            [2.983124465007969, 44.092321204600104],
            [3.0013702667944377, 44.04929301287973],
            [3.0610306401592515, 44.06242448804308],
            [3.0428240371279047, 44.10546209085589],
            [2.983124465007969, 44.092321204600104],
        ]],
    },
    "bbox": [2.983124465007969, 44.04929301287973, 3.0610306401592515, 44.10546209085589],
    "properties": {
        "datetime": "2026-08-26T21:18:59.174Z",
        "created": "2026-09-02T16:51:42Z",
        "start_datetime": "2026-08-26T21:18:50.267Z",
        "end_datetime": "2026-08-26T21:19:08.081Z",
        "platform": "ICEYE-X58",
        "constellation": "ICEYE",
        "sar:instrument_mode": "spotlight",
        "sar:frequency_band": "X",
        "sar:center_frequency": 9600000000,
        "sar:polarizations": ["VV"],
        "sar:product_type": "GRD-COG",
        "sar:resolution_range": 0.357529,
        "sar:resolution_azimuth": 0.5,
        "sar:pixel_spacing_range": 0.25,
        "sar:pixel_spacing_azimuth": 0.25,
        "sar:looks_range": 1,
        "sar:looks_azimuth": 6,
        "sar:observation_direction": "left",
        "sat:orbit_state": "ascending",
        "view:off_nadir": 40.262718,
        "view:azimuth": 73.021845,
        "view:incidence_angle": 44.327586,
        "processing:software": {"forge": "v1.6.0", "processor": "ICEYE_I_1.5.20"},
        "proj:code": "EPSG:4326",
        "proj:shape": [20000, 20000],
        "proj:centroid": {"lat": 44.0776, "lon": 3.0231},
        "proj:transform": [3.04, 1e-6, -2e-6, 44.1, -2e-6, -6e-7],
        "iceye:processing_mode": "SLEDF",
    },
    "assets": {
        "grd-cog": {
            "href": "ICEYE_SPF4UB_20260826T211850Z_10395136_X58_SLEDF_GRD.tif",
            "type": "image/tiff; application=geotiff; profile=cloud-optimized",
            "roles": ["data"],
        },
        "grd-json": {
            "href": "ICEYE_SPF4UB_20260826T211850Z_10395136_X58_SLEDF_GRD.json",
            "type": "application/geo+json",
            "roles": ["metadata"],
        },
    },
}


def _make_entries(root: str, names: list[str]):
    return [SimpleNamespace(name=n, path=os.path.join(root, n), is_dir=False) for n in names]


class TestIceyeStacDriver(unittest.TestCase):

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="iceye_stac_test_")
        Driver.init({
            "build_overview_when_remote": True,
            "build_overview_when_local": True,
        })
        self.driver = Driver()
        self.driver.assets_dir = self.tmpdir

    def _stream_from_map(self, json_map: dict[str, dict]):
        def _fake_stream(path: str):
            payload = json.dumps(json_map[path]).encode("utf-8")
            return io.BytesIO(payload)
        return _fake_stream

    def test_check_path_sledf_multiproduct_prefers_grd_without_opening_files(self):
        root = "gs://gisaia-public/test-aias/iceye/ICEYE_SPF4UB_20260826T211850Z_10395136_X58_SLEDF"
        prefix = "ICEYE_SPF4UB_20260826T211850Z_10395136_X58_SLEDF"
        files = [
            f"{prefix}.json",
            f"{prefix}_CSI.tif",
            f"{prefix}_GRD.json",
            f"{prefix}_GRD.tif",
            f"{prefix}_QLK.json",
            f"{prefix}_QLK.kml",
            f"{prefix}_QLK.tif",
            f"{prefix}_SLC.json",
            f"{prefix}_SLC.tif",
            f"{prefix}_VID.json",
            f"{prefix}_VID.tif",
        ]

        with patch("extensions.aproc.proc.ingest.drivers.impl.iceye_stac.AccessManager.is_dir", return_value=True), \
             patch("extensions.aproc.proc.ingest.drivers.impl.iceye_stac.AccessManager.listdir", return_value=_make_entries(root, files)), \
             patch("extensions.aproc.proc.ingest.drivers.impl.iceye_stac.AccessManager.stream") as mock_stream:
            self.assertTrue(self.driver.__check_path__(root))

        mock_stream.assert_not_called()
        self.assertEqual(self.driver.tif_path, os.path.join(root, f"{prefix}_GRD.tif"))
        self.assertEqual(self.driver.md_path, os.path.join(root, f"{prefix}_GRD.json"))
        self.assertEqual(self.driver.scene_md_path, os.path.join(root, f"{prefix}.json"))
        self.assertEqual(self.driver.qlk_tif_path, os.path.join(root, f"{prefix}_QLK.tif"))
        self.assertEqual(
            self.driver.extra_tif_paths,
            [
                ("csi", os.path.join(root, f"{prefix}_CSI.tif")),
                ("slc", os.path.join(root, f"{prefix}_SLC.tif")),
                ("vid", os.path.join(root, f"{prefix}_VID.tif")),
            ],
        )
        self.assertEqual(
            self.driver.extra_md_paths,
            [
                ("scene_metadata", os.path.join(root, f"{prefix}.json")),
                ("slc_metadata", os.path.join(root, f"{prefix}_SLC.json")),
                ("vid_metadata", os.path.join(root, f"{prefix}_VID.json")),
            ],
        )
        self.assertIsNone(self.driver.quicklook_path)
        self.assertIsNone(self.driver.thumbnail_path)

        with patch("extensions.aproc.proc.ingest.drivers.impl.image_driver_helper.AccessManager.get_size", return_value=100), \
             patch("extensions.aproc.proc.ingest.drivers.impl.iceye_stac.AccessManager.get_size", return_value=200):
            assets = self.driver.identify_assets(root)

        by_name = {a.name: a for a in assets}
        self.assertEqual(
            set(by_name.keys()),
            {"archive", "data", "csi", "slc", "vid", "metadata", "scene_metadata", "slc_metadata", "vid_metadata"},
        )
        for name in ("data", "csi", "slc", "vid"):
            self.assertEqual(by_name[name].roles, [Role.data.value])
            self.assertEqual(by_name[name].asset_format, AssetFormat.geotiff.value)
            self.assertEqual(by_name[name].type, MimeType.GEOTIFF.value)
            self.assertFalse(by_name[name].airs__managed)
        for name in ("metadata", "scene_metadata", "slc_metadata", "vid_metadata"):
            self.assertEqual(by_name[name].roles, [Role.metadata.value])
            self.assertEqual(by_name[name].asset_format, AssetFormat.geojson.value)
            self.assertEqual(by_name[name].type, MimeType.GEOJSON.value)
            self.assertFalse(by_name[name].airs__managed)

    def test_check_path_grd_only_directory(self):
        root = "gs://gisaia-public/test-aias/iceye/ICEYE_SPF4UB_20260826T211850Z_10395136_X58_SLEDF_GRD"
        prefix = "ICEYE_SPF4UB_20260826T211850Z_10395136_X58_SLEDF_GRD"
        files = [f"{prefix}.json", f"{prefix}.tif"]

        with patch("extensions.aproc.proc.ingest.drivers.impl.iceye_stac.AccessManager.is_dir", return_value=True), \
             patch("extensions.aproc.proc.ingest.drivers.impl.iceye_stac.AccessManager.listdir", return_value=_make_entries(root, files)), \
             patch("extensions.aproc.proc.ingest.drivers.impl.iceye_stac.AccessManager.stream") as mock_stream:
            self.assertTrue(self.driver.__check_path__(root))

        mock_stream.assert_not_called()
        self.assertEqual(self.driver.tif_path, os.path.join(root, f"{prefix}.tif"))
        self.assertEqual(self.driver.md_path, os.path.join(root, f"{prefix}.json"))
        self.assertIsNone(self.driver.scene_md_path)
        self.assertIsNone(self.driver.qlk_tif_path)
        self.assertIsNone(self.driver.quicklook_path)
        self.assertIsNone(self.driver.thumbnail_path)

    def test_check_path_rejects_legacy_xml_with_thumbnail_json(self):
        root = "gs://gisaia-public/test-aias/iceye/ICEYE-Scan-mode/2631255"
        files = [
            "ICEYE_X11_GRD_SC_2631255_20230902T005432.tif",
            "ICEYE_X11_GRD_SC_2631255_20230902T005432.xml",
            "ICEYE_X11_QUICKLOOK_SC_2631255_20230902T005432.png",
            "ICEYE_X11_THUMBNAIL_SC_2631255_20230902T005432.json",
            "ICEYE_X11_THUMBNAIL_SC_2631255_20230902T005432.png",
        ]

        with patch("extensions.aproc.proc.ingest.drivers.impl.iceye_stac.AccessManager.is_dir", return_value=True), \
             patch("extensions.aproc.proc.ingest.drivers.impl.iceye_stac.AccessManager.listdir", return_value=_make_entries(root, files)), \
             patch("extensions.aproc.proc.ingest.drivers.impl.iceye_stac.AccessManager.stream") as mock_stream:
            self.assertFalse(self.driver.__check_path__(root))

        mock_stream.assert_not_called()

    def test_check_path_accepts_sledp_with_sicd_xml(self):
        root = "/data/ICEYE_U2ED5W_20260402T140920Z_9438844_X38_SLEDP"
        files = [
            "ICEYE_U2ED5W_20260402T140920Z_9438844_X38_SLEDP_GRD.tif",
            "ICEYE_U2ED5W_20260402T140920Z_9438844_X38_SLEDP_GRD.json",
            "ICEYE_X38_SICD_SLEDP_9438844_20260402T140920.xml",
        ]

        with patch("extensions.aproc.proc.ingest.drivers.impl.iceye_stac.AccessManager.is_dir", return_value=True), \
             patch("extensions.aproc.proc.ingest.drivers.impl.iceye_stac.AccessManager.listdir", return_value=_make_entries(root, files)), \
             patch("extensions.aproc.proc.ingest.drivers.impl.iceye_stac.AccessManager.stream") as mock_stream:
            self.assertTrue(self.driver.__check_path__(root))

        mock_stream.assert_not_called()

    def test_check_path_minimal_scene_json_and_slc_tif(self):
        root = "/data/ICEYE_MINIMAL"
        files = [
            "ICEYE_MINIMAL.json",
            "ICEYE_MINIMAL_SLC.tif",
        ]

        with patch("extensions.aproc.proc.ingest.drivers.impl.iceye_stac.AccessManager.is_dir", return_value=True), \
             patch("extensions.aproc.proc.ingest.drivers.impl.iceye_stac.AccessManager.listdir", return_value=_make_entries(root, files)), \
             patch("extensions.aproc.proc.ingest.drivers.impl.iceye_stac.AccessManager.stream") as mock_stream:
            self.assertTrue(self.driver.__check_path__(root))

        mock_stream.assert_not_called()
        self.assertEqual(self.driver.tif_path, os.path.join(root, "ICEYE_MINIMAL_SLC.tif"))
        self.assertEqual(self.driver.md_path, os.path.join(root, "ICEYE_MINIMAL.json"))

    def test_metadata_extraction_product_grd_json(self):
        root = "gs://bucket/ICEYE_SPF4UB_20260826T211850Z_10395136_X58_SLEDF"
        self.driver.tif_path = os.path.join(root, "ICEYE_SPF4UB_20260826T211850Z_10395136_X58_SLEDF_GRD.tif")
        self.driver.md_path = os.path.join(root, "ICEYE_SPF4UB_20260826T211850Z_10395136_X58_SLEDF_GRD.json")
        json_map = {self.driver.md_path: copy.deepcopy(SAMPLE_GRD_JSON)}

        with patch("extensions.aproc.proc.ingest.drivers.impl.image_driver_helper.AccessManager.get_size", return_value=12345), \
             patch("extensions.aproc.proc.ingest.drivers.impl.iceye_stac.AccessManager.stream", side_effect=self._stream_from_map(json_map)), \
             patch("extensions.aproc.proc.ingest.drivers.impl.iceye_stac.AccessManager.get_gdal_proj", return_value=None), \
             patch("extensions.aproc.proc.ingest.drivers.impl.iceye_stac.get_epsg_from_gdal_info_gcps", return_value=None):
            assets = self.driver.identify_assets(root)
            md = self.driver.load_metadata(root)
            item = self.driver.build_core_item(root, assets, md)
            item = self.driver.add_major_metadata(root, item, md)
            item = self.driver.add_minor_metadata(root, item, md)

        self.assertEqual(item.properties.constellation, "ICEYE")
        self.assertEqual(item.properties.satellite, "ICEYE-X58")
        self.assertEqual(item.properties.platform, "ICEYE-X58")
        self.assertEqual(item.properties.instrument, "ICEYE-X58")
        self.assertEqual(item.properties.sensor, "ICEYE-X58")
        self.assertEqual(item.properties.sensor_type, SensorType.SAR.value)
        self.assertEqual(item.properties.sensor_mode, "spotlight")
        self.assertEqual(item.properties.item_format, ItemFormat.iceye.value)
        self.assertEqual(item.properties.item_type, ResourceType.gridded.value)
        self.assertEqual(item.properties.observation_type, ObservationType.radar.value)
        self.assertEqual(item.properties.main_asset_format, AssetFormat.geotiff.value)
        self.assertEqual(item.properties.main_asset_name, Role.data.value)
        self.assertEqual(item.properties.processing__level, "GRD")
        self.assertEqual(item.properties.secondary_id, SAMPLE_GRD_JSON["id"])
        self.assertAlmostEqual(item.properties.gsd, 0.25)
        self.assertEqual(item.properties.proj__epsg, 4326)
        self.assertAlmostEqual(item.properties.sar__center_frequency, 9.6)
        self.assertEqual(item.properties.sar__polarizations, ["VV"])
        self.assertEqual(item.properties.sar__product_type, "GRD-COG")
        self.assertEqual(item.properties.acq__acquisition_mode, "SLEDF")
        self.assertEqual(item.properties.acq__acquisition_orbit_direction, "ascending")
        self.assertEqual(item.properties.view__azimuth, 73.021845)
        self.assertEqual(item.properties.processing__software, {"forge": "v1.6.0", "processor": "ICEYE_I_1.5.20"})
        self.assertIsNotNone(item.properties.created)
        self.assertEqual(item.centroid, [3.0231, 44.0776])
        self.assertEqual(item.assets[Role.data.value].type, MimeType.GEOTIFF.value)
        self.assertEqual(item.assets[Role.data.value].asset_format, AssetFormat.geotiff.value)
        self.assertFalse(item.assets[Role.data.value].airs__managed)
        self.assertEqual(item.assets[Role.metadata.value].type, MimeType.GEOJSON.value)
        self.assertNotIn(AssetFormat.cog.value.lower(), item.assets)
        self.assertNotIn(AssetFormat.overview_cog.value.lower(), item.assets)

    def test_metadata_extraction_scene_only_json_strips_3d_and_keeps_ghz(self):
        root = "gs://bucket/ICEYE_SCENE_ONLY"
        self.driver.tif_path = os.path.join(root, "ICEYE_SCENE_ONLY_GRD.tif")
        self.driver.md_path = os.path.join(root, "ICEYE_SCENE_ONLY.json")
        json_map = {self.driver.md_path: copy.deepcopy(SAMPLE_SCENE_JSON)}

        with patch("extensions.aproc.proc.ingest.drivers.impl.image_driver_helper.AccessManager.get_size", return_value=12345), \
             patch("extensions.aproc.proc.ingest.drivers.impl.iceye_stac.AccessManager.stream", side_effect=self._stream_from_map(json_map)), \
             patch("extensions.aproc.proc.ingest.drivers.impl.iceye_stac.AccessManager.get_gdal_proj", return_value=None), \
             patch("extensions.aproc.proc.ingest.drivers.impl.iceye_stac.get_epsg_from_gdal_info_gcps", return_value=None):
            assets = self.driver.identify_assets(root)
            md = self.driver.load_metadata(root)
            item = self.driver.build_core_item(root, assets, md)
            item = self.driver.add_major_metadata(root, item, md)
            item = self.driver.add_minor_metadata(root, item, md)

        self.assertEqual(len(item.geometry["coordinates"][0][0]), 2)
        self.assertEqual(item.properties.processing__level, "GRD")
        self.assertAlmostEqual(item.properties.sar__center_frequency, 9.6)
        self.assertEqual(item.properties.sar__polarizations, ["VV"])
        self.assertEqual(item.properties.main_asset_format, AssetFormat.geotiff.value)

    def test_preview_uses_qlk_tif_when_pngs_missing(self):
        root = "gs://bucket/ICEYE_SPF4UB"
        self.driver.tif_path = os.path.join(root, "ICEYE_SPF4UB_GRD.tif")
        self.driver.md_path = os.path.join(root, "ICEYE_SPF4UB_GRD.json")
        self.driver.qlk_tif_path = os.path.join(root, "ICEYE_SPF4UB_QLK.tif")

        with patch("extensions.aproc.proc.ingest.drivers.impl.image_driver_helper.AccessManager.get_size", return_value=100), \
             patch("extensions.aproc.proc.ingest.drivers.ingest_driver.AccessManager.makedir"), \
             patch("extensions.aproc.proc.ingest.drivers.impl.iceye_stac.AccessManager.get_size", return_value=200), \
             patch("extensions.aproc.proc.ingest.drivers.impl.iceye_stac.raster_to_jpg") as mock_r2j, \
             patch("extensions.aproc.proc.ingest.drivers.impl.iceye_stac.downsample_image") as mock_ds:
            assets = self.driver.identify_assets(root)
            assets = self.driver.fetch_assets(root, assets)
            assets = self.driver.transform_assets(root, assets)

        mock_r2j.assert_called_once()
        self.assertEqual(mock_r2j.call_args.args[0], self.driver.qlk_tif_path)
        self.assertFalse(mock_r2j.call_args.kwargs["stretch"])
        mock_ds.assert_called_once()
        asset_names = [a.name for a in assets]
        self.assertIn(Role.overview.value, asset_names)
        self.assertIn(Role.thumbnail.value, asset_names)

    def test_preview_falls_back_to_data_tif_when_no_qlk(self):
        root = "gs://bucket/ICEYE_SPF4UB_GRD"
        self.driver.tif_path = os.path.join(root, "ICEYE_SPF4UB_GRD.tif")
        self.driver.md_path = os.path.join(root, "ICEYE_SPF4UB_GRD.json")

        with patch("extensions.aproc.proc.ingest.drivers.impl.image_driver_helper.AccessManager.get_size", return_value=100), \
             patch("extensions.aproc.proc.ingest.drivers.ingest_driver.AccessManager.makedir"), \
             patch("extensions.aproc.proc.ingest.drivers.impl.iceye_stac.AccessManager.get_size", return_value=200), \
             patch("extensions.aproc.proc.ingest.drivers.ingest_driver.AccessManager.is_local", return_value=False), \
             patch("extensions.aproc.proc.ingest.drivers.impl.iceye_stac.raster_to_jpg") as mock_r2j, \
             patch("extensions.aproc.proc.ingest.drivers.impl.iceye_stac.downsample_image") as mock_ds:
            assets = self.driver.identify_assets(root)
            assets = self.driver.fetch_assets(root, assets)
            assets = self.driver.transform_assets(root, assets)

        mock_r2j.assert_called_once()
        self.assertEqual(mock_r2j.call_args.args[0], self.driver.tif_path)
        self.assertTrue(mock_r2j.call_args.kwargs["stretch"])
        mock_ds.assert_called_once()

    def test_preview_qlk_png_only_pulls_locally_and_downsamples_thumbnail(self):
        root = "gs://bucket/ICEYE_QLK_ONLY"
        self.driver.tif_path = os.path.join(root, "ICEYE_QLK_ONLY_GRD.tif")
        self.driver.md_path = os.path.join(root, "ICEYE_QLK_ONLY_GRD.json")
        self.driver.quicklook_path = os.path.join(root, "ICEYE_QLK_ONLY_QLK.png")

        with patch("extensions.aproc.proc.ingest.drivers.impl.image_driver_helper.AccessManager.get_size", return_value=100), \
             patch("extensions.aproc.proc.ingest.drivers.impl.image_driver_helper.AccessManager.is_local", return_value=False), \
             patch("extensions.aproc.proc.ingest.drivers.impl.image_driver_helper.AccessManager.pull") as mock_pull, \
             patch("extensions.aproc.proc.ingest.drivers.ingest_driver.AccessManager.makedir"), \
             patch("extensions.aproc.proc.ingest.drivers.impl.iceye_stac.AccessManager.get_size", return_value=50), \
             patch("extensions.aproc.proc.ingest.drivers.impl.iceye_stac.raster_to_jpg") as mock_r2j, \
             patch("extensions.aproc.proc.ingest.drivers.impl.iceye_stac.downsample_image") as mock_ds:
            assets = self.driver.identify_assets(root)
            assets = self.driver.fetch_assets(root, assets)
            assets = self.driver.transform_assets(root, assets)

        mock_pull.assert_called_once()
        mock_r2j.assert_not_called()
        mock_ds.assert_called_once()
        overview_assets = [a for a in assets if a.name == Role.overview.value]
        self.assertEqual(len(overview_assets), 1)
        self.assertTrue(overview_assets[0].href.endswith(".png"))
        thumb_assets = [a for a in assets if a.name == Role.thumbnail.value]
        self.assertEqual(len(thumb_assets), 1)
        self.assertEqual(thumb_assets[0].asset_format, AssetFormat.png.value)

    def test_preview_uses_existing_qlk_and_thm_pngs(self):
        root = "gs://bucket/ICEYE_FULL"
        self.driver.tif_path = os.path.join(root, "ICEYE_FULL_GRD.tif")
        self.driver.md_path = os.path.join(root, "ICEYE_FULL_GRD.json")
        self.driver.quicklook_path = os.path.join(root, "ICEYE_FULL_QLK.png")
        self.driver.thumbnail_path = os.path.join(root, "ICEYE_FULL_THM.png")

        with patch("extensions.aproc.proc.ingest.drivers.impl.image_driver_helper.AccessManager.get_size", return_value=100), \
             patch("extensions.aproc.proc.ingest.drivers.impl.iceye_stac.raster_to_jpg") as mock_r2j, \
             patch("extensions.aproc.proc.ingest.drivers.impl.iceye_stac.downsample_image") as mock_ds:
            assets = self.driver.identify_assets(root)
            assets = self.driver.fetch_assets(root, assets)
            assets = self.driver.transform_assets(root, assets)

        mock_r2j.assert_not_called()
        mock_ds.assert_not_called()
        by_name = {a.name: a for a in assets}
        self.assertEqual(by_name[Role.overview.value].href, self.driver.quicklook_path)
        self.assertEqual(by_name[Role.thumbnail.value].href, self.driver.thumbnail_path)
        self.assertTrue(by_name[Role.overview.value].airs__managed)
        self.assertTrue(by_name[Role.thumbnail.value].airs__managed)

    def test_drivers_yaml_priority_iceye_stac_before_iceye(self):
        drivers_yaml = os.path.join(os.path.dirname(__file__), "..", "conf", "drivers.yaml")
        with open(drivers_yaml, "r", encoding="utf-8") as f:
            cfg = yaml.safe_load(f)
        priorities = {d["name"]: d["priority"] for d in cfg["drivers"]}
        self.assertIn("iceye_stac", priorities)
        self.assertIn("iceye", priorities)
        self.assertLess(priorities["iceye_stac"], priorities["iceye"])


if __name__ == "__main__":
    unittest.main()
