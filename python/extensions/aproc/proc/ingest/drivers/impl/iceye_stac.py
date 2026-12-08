import json
import os
import re
from typing import Any

from aias_common.access.manager import AccessManager
from airs.core.models.model import (Asset, AssetFormat, Item, ItemFormat,
                                    MimeType, ObservationType, Properties,
                                    ResourceType, Role, SensorType)
from dateutil import parser
from extensions.aproc.proc.ingest.drivers.impl.image_driver_helper import \
    ImageDriverHelper
from extensions.aproc.proc.ingest.drivers.impl.utils import (
    downsample_image, get_bbox, get_centroid, get_epsg,
    get_epsg_from_gdal_info_gcps, raster_to_jpg)
from extensions.aproc.proc.ingest.drivers.ingest_driver import IngestDriver

# ICEYE Data Product Specification (v6.0.8, Sections 5.2.1 & 5.6.1):
# Standard STAC/COG product codes are GRD, SLC, CSI, VID, QLK, and THM (thumbnail).
DATA_TIF_PRIORITY = ("_GRD", "_CSI", "_SLC", "_VID")
PRODUCT_SUFFIXES = ("_GRD", "_CSI", "_SLC", "_VID", "_QLK", "_THM")
LEGACY_ICEYE_NAME_RE = re.compile(r"^ICEYE_X\d+_")


class Driver(IngestDriver):

    def __init__(self):
        super().__init__()
        self.tif_path: str | None = None
        self.md_path: str | None = None
        self.scene_md_path: str | None = None
        self.extra_tif_paths: list[tuple[str, str]] = []
        self.extra_md_paths: list[tuple[str, str]] = []
        self.qlk_tif_path: str | None = None
        self.quicklook_path: str | None = None
        self.thumbnail_path: str | None = None

    # Implements drivers method
    @staticmethod
    def init(configuration: dict):
        ImageDriverHelper.init(Driver, configuration)

    # Implements drivers method
    def identify_assets(self, url: str) -> list[Asset]:
        assets: list[Asset] = []
        ImageDriverHelper.add_archive(assets, url)

        ImageDriverHelper.add_asset(assets, self.tif_path, Role.data,
                                    MimeType.GEOTIFF, AssetFormat.geotiff, ResourceType.gridded)
        for asset_name, tif_path in self.extra_tif_paths:
            assets.append(Asset(
                href=tif_path,
                size=AccessManager.get_size(tif_path),
                roles=[Role.data.value],
                name=asset_name,
                type=MimeType.GEOTIFF.value,
                description=f"{asset_name} data",
                airs__managed=False,
                asset_format=AssetFormat.geotiff.value,
                asset_type=ResourceType.gridded.value,
            ))

        ImageDriverHelper.add_asset(assets, self.md_path, Role.metadata,
                                    MimeType.GEOJSON, AssetFormat.geojson, ResourceType.other)
        for asset_name, md_path in self.extra_md_paths:
            assets.append(Asset(
                href=md_path,
                size=AccessManager.get_size(md_path),
                roles=[Role.metadata.value],
                name=asset_name,
                type=MimeType.GEOJSON.value,
                description=asset_name.replace("_", " "),
                airs__managed=False,
                asset_format=AssetFormat.geojson.value,
                asset_type=ResourceType.other.value,
            ))

        if self.quicklook_path:
            ImageDriverHelper.add_asset(assets, self.quicklook_path, Role.overview,
                                        MimeType.PNG, AssetFormat.png, ResourceType.other, airs__managed=True)
        if self.thumbnail_path:
            ImageDriverHelper.add_asset(assets, self.thumbnail_path, Role.thumbnail,
                                        MimeType.PNG, AssetFormat.png, ResourceType.other, airs__managed=True)
        return assets

    # Implements drivers method
    def fetch_assets(self, url: str, assets: list[Asset]) -> list[Asset]:
        if self.quicklook_path and self.thumbnail_path is None:
            quicklook = ImageDriverHelper.make_local_preview_asset(
                self, url, self.quicklook_path, MimeType.PNG, AssetFormat.png
            )
            self.quicklook_path = quicklook.href
            assets = [a for a in assets if a.name != Role.overview.value]
            assets.append(quicklook)
        return assets

    # Implements drivers method
    def transform_assets(self, url: str, assets: list[Asset]) -> list[Asset]:
        if self.quicklook_path is None:
            source_tif = None
            stretch = False
            # if qlk_tif_path exists, use it to build the quicklook in jpg
            if self.qlk_tif_path:
                source_tif = self.qlk_tif_path
                stretch = False
            elif IngestDriver.must_build_preview(Driver.configuration, self.tif_path, local_remote_both="both"):
                source_tif = self.tif_path
                stretch = Driver.configuration.get("overview_stretch", True)

            if source_tif is not None:
                Driver.LOGGER.debug(f"Building overview from {source_tif} for {url}")
                quicklook = ImageDriverHelper.prepare_preview_asset(
                    self, url, Role.overview, MimeType.JPG, AssetFormat.jpg
                )
                raster_to_jpg(
                    source_tif,
                    Driver.OVERVIEW_SIZE,
                    Driver.OVERVIEW_SIZE,
                    output_path=quicklook.href,
                    stretch=stretch,
                )
                quicklook.size = AccessManager.get_size(quicklook.href)
                self.quicklook_path = quicklook.href
                assets.append(quicklook)

        if self.thumbnail_path is None and self.quicklook_path is not None:
            if self.quicklook_path.lower().endswith(".png"):
                thumbnail_type = MimeType.PNG
                thumbnail_format = AssetFormat.png
            else:
                thumbnail_type = MimeType.JPG
                thumbnail_format = AssetFormat.jpg
            Driver.LOGGER.debug(f"Building thumbnail from {self.quicklook_path} for {url}")
            thumbnail = ImageDriverHelper.prepare_preview_asset(
                self, url, Role.thumbnail, thumbnail_type, thumbnail_format
            )
            downsample_image(self.quicklook_path, thumbnail.href, Driver.THUMBNAIL_DOWNSAMPLE_FACTOR)
            thumbnail.size = AccessManager.get_size(thumbnail.href)
            assets.append(thumbnail)

        return assets

    def load_metadata(self, url: str) -> dict[str, Any]:
        with AccessManager.stream(self.md_path) as fb:
            metadata = json.load(fb)

        if self.scene_md_path and self.scene_md_path != self.md_path:
            try:
                with AccessManager.stream(self.scene_md_path) as fb:
                    scene = json.load(fb)
                if isinstance(scene, dict) and isinstance(scene.get("properties"), dict):
                    merged_props = dict(scene["properties"])
                    merged_props.update(metadata.get("properties", {}))
                    metadata = {**metadata, "properties": merged_props}
            except Exception as e:
                Driver.LOGGER.debug(f"Could not merge scene STAC metadata from {self.scene_md_path}: {e}")

        return metadata

    def build_core_item(self, url: str, assets: list[Asset], metadata: dict[str, Any]) -> Item:
        geometry = metadata["geometry"]
        if geometry.get("type") == "Polygon" and geometry.get("coordinates"):
            geometry = {
                **geometry,
                "coordinates": [
                    [coords[:2] for coords in ring]
                    for ring in geometry["coordinates"]
                ],
            }

        bbox = metadata.get("bbox")
        if not bbox and geometry.get("coordinates"):
            bbox = get_bbox(geometry["coordinates"][0])

        props = metadata.get("properties", {})
        proj_centroid = props.get("proj:centroid")
        if isinstance(proj_centroid, dict) and "lon" in proj_centroid and "lat" in proj_centroid:
            centroid = [float(proj_centroid["lon"]), float(proj_centroid["lat"])]
        else:
            centroid = get_centroid(geometry)

        dt_str = props.get("datetime") or props.get("start_datetime")
        start_dt_str = props.get("start_datetime") or dt_str
        end_dt_str = props.get("end_datetime") or dt_str

        dt = parser.parse(dt_str) if dt_str else None
        start_dt = parser.parse(start_dt_str) if start_dt_str else None
        end_dt = parser.parse(end_dt_str) if end_dt_str else None

        constellation = (props.get("constellation") or "ICEYE").upper()

        item = Item(
            geometry=geometry,
            bbox=bbox,
            centroid=centroid,
            properties=Properties(
                datetime=dt,
                start_datetime=start_dt,
                end_datetime=end_dt,
                constellation=constellation,
                sensor_type=SensorType.SAR.value,
                item_format=ItemFormat.iceye.value,
                item_type=ResourceType.gridded.value,
                main_asset_format=AssetFormat.geotiff.value,
                main_asset_name=Role.data.value,
                observation_type=ObservationType.radar.value,
            ),
            assets={asset.name: asset for asset in assets},
        )
        return item

    def add_major_metadata(self, url: str, item: Item, metadata: dict[str, Any]) -> Item:
        props = metadata.get("properties", {})
        platform = props.get("platform")
        item.properties.satellite = platform
        item.properties.platform = platform
        item.properties.secondary_id = metadata.get("id")

        processing_level = props.get("processing:level")
        if not processing_level:
            product_type = props.get("sar:product_type")
            if isinstance(product_type, str) and product_type:
                processing_level = product_type.split("-")[0]
            elif self.tif_path:
                stem_upper = os.path.splitext(os.path.basename(self.tif_path))[0].upper()
                for suffix in DATA_TIF_PRIORITY:
                    if stem_upper.endswith(suffix):
                        processing_level = suffix.lstrip("_")
                        break
        item.properties.processing__level = processing_level

        gsd = props.get("gsd")
        if gsd is None:
            ps_range = props.get("sar:pixel_spacing_range")
            ps_azimuth = props.get("sar:pixel_spacing_azimuth")
            if ps_range is not None and ps_azimuth is not None:
                gsd = (float(ps_range) + float(ps_azimuth)) / 2.0
            else:
                res_range = props.get("sar:resolution_range")
                res_azimuth = props.get("sar:resolution_azimuth")
                if res_range is not None and res_azimuth is not None:
                    gsd = (float(res_range) + float(res_azimuth)) / 2.0
        item.properties.gsd = gsd

        epsg = get_epsg(AccessManager.get_gdal_proj(self.tif_path))
        if epsg is None:
            epsg = get_epsg_from_gdal_info_gcps(self.tif_path)
        if epsg is None:
            epsg = props.get("proj:epsg")
        if epsg is None:
            proj_code = props.get("proj:code")
            if isinstance(proj_code, str) and proj_code.upper().startswith("EPSG:"):
                try:
                    epsg = int(proj_code.split(":", 1)[1])
                except ValueError:
                    epsg = None
        item.properties.proj__epsg = epsg

        return item

    def add_minor_metadata(self, url: str, item: Item, metadata: dict[str, Any]) -> Item:
        props = metadata.get("properties", {})

        item.properties.instrument = item.properties.satellite
        item.properties.sensor = item.properties.satellite
        item.properties.sensor_mode = props.get("sar:instrument_mode")

        item.properties.acq__acquisition_mode = props.get("iceye:processing_mode")
        item.properties.acq__acquisition_orbit_direction = props.get("sat:orbit_state")
        item.properties.sat__orbit_state = props.get("sat:orbit_state")

        created = props.get("created")
        if created:
            try:
                item.properties.created = int(parser.parse(created).timestamp())
            except (ValueError, TypeError):
                pass

        processing_software = props.get("processing:software")
        if isinstance(processing_software, dict):
            item.properties.processing__software = processing_software

        item.properties.view__off_nadir = props.get("view:off_nadir")
        item.properties.view__incidence_angle = props.get("view:incidence_angle")
        item.properties.view__azimuth = props.get("view:azimuth")

        item.properties.sar__instrument_mode = props.get("sar:instrument_mode")
        item.properties.sar__frequency_band = props.get("sar:frequency_band")

        center_freq = props.get("sar:center_frequency")
        if center_freq is not None:
            center_freq = float(center_freq)
            # Product-level JSONs store center frequency in Hz while scene JSONs and AIRS use GHz
            if center_freq > 1e6:
                center_freq = center_freq / 1e9
            item.properties.sar__center_frequency = center_freq

        polarizations = props.get("sar:polarizations")
        if isinstance(polarizations, list) and len(polarizations) > 0:
            item.properties.sar__polarizations = [str(p).upper() for p in polarizations]

        item.properties.sar__product_type = props.get("sar:product_type")
        item.properties.sar__resolution_range = props.get("sar:resolution_range")
        item.properties.sar__resolution_azimuth = props.get("sar:resolution_azimuth")
        item.properties.sar__pixel_spacing_range = props.get("sar:pixel_spacing_range")
        item.properties.sar__pixel_spacing_azimuth = props.get("sar:pixel_spacing_azimuth")
        item.properties.sar__looks_range = props.get("sar:looks_range")
        item.properties.sar__looks_azimuth = props.get("sar:looks_azimuth")
        item.properties.sar__observation_direction = props.get("sar:observation_direction")

        item.properties.proj__shape = props.get("proj:shape")
        item.properties.proj__transform = props.get("proj:transform")

        return item

    @staticmethod
    def _product_code_from_filename(filename: str) -> str | None:
        stem = os.path.splitext(filename)[0].upper()
        for suffix in DATA_TIF_PRIORITY:
            if stem.endswith(suffix):
                return suffix.lstrip("_").lower()
        return None

    @staticmethod
    def _select_primary_tif(data_tifs: list[tuple[str, str]]) -> str | None:
        if not data_tifs:
            return None
        sorted_tifs = sorted(data_tifs, key=lambda item: item[0].upper())
        for suffix in DATA_TIF_PRIORITY:
            for name, file_path in sorted_tifs:
                stem = os.path.splitext(name)[0].upper()
                if stem.endswith(suffix):
                    return file_path
        return sorted_tifs[0][1]

    @staticmethod
    def _select_metadata_jsons(
        json_candidates: list[tuple[str, str]], tif_path: str
    ) -> tuple[str | None, str | None]:
        tif_stem = os.path.splitext(os.path.basename(tif_path))[0].upper()
        sorted_jsons = sorted(json_candidates, key=lambda item: item[0].upper())

        exact_match: str | None = None
        scene_json: str | None = None
        grd_json: str | None = None
        other_json: str | None = None

        for name, file_path in sorted_jsons:
            stem = os.path.splitext(name)[0].upper()
            if stem == tif_stem and exact_match is None:
                exact_match = file_path
            elif not any(stem.endswith(suffix) for suffix in PRODUCT_SUFFIXES) and scene_json is None:
                scene_json = file_path
            elif stem.endswith("_GRD") and grd_json is None:
                grd_json = file_path
            elif other_json is None:
                other_json = file_path

        primary = exact_match or scene_json or grd_json or other_json
        secondary_scene = scene_json if scene_json and scene_json != primary else None
        return primary, secondary_scene

    def _collect_extra_assets(
        self, data_tifs: list[tuple[str, str]], json_candidates: list[tuple[str, str]]
    ):
        used_names = {
            Role.archive.value,
            Role.data.value,
            Role.metadata.value,
            Role.overview.value,
            Role.thumbnail.value,
        }

        for name, file_path in sorted(data_tifs, key=lambda item: item[0].upper()):
            if file_path == self.tif_path:
                continue
            code = self._product_code_from_filename(name)
            asset_name = code if code and code not in used_names else os.path.splitext(name)[0].lower()
            if asset_name not in used_names:
                used_names.add(asset_name)
                self.extra_tif_paths.append((asset_name, file_path))

        for name, file_path in sorted(json_candidates, key=lambda item: item[0].upper()):
            if file_path == self.md_path:
                continue
            if file_path == self.scene_md_path:
                candidate_name = "scene_metadata"
            else:
                code = self._product_code_from_filename(name)
                candidate_name = f"{code}_metadata" if code else f"{os.path.splitext(name)[0].lower()}_metadata"
            asset_name = candidate_name if candidate_name not in used_names else f"{os.path.splitext(name)[0].lower()}_metadata"
            if asset_name not in used_names:
                used_names.add(asset_name)
                self.extra_md_paths.append((asset_name, file_path))

    def __check_path__(self, path: str) -> bool:
        self.__init__()

        if not AccessManager.is_dir(path):
            return False

        data_tifs: list[tuple[str, str]] = []
        json_candidates: list[tuple[str, str]] = []

        for file in AccessManager.listdir(path):
            if file.is_dir:
                continue
            name_upper = file.name.upper()
            if not name_upper.startswith("ICEYE_") or LEGACY_ICEYE_NAME_RE.match(name_upper):
                continue

            if name_upper.endswith((".TIF", ".TIFF")):
                stem = os.path.splitext(name_upper)[0]
                if stem.endswith("_QLK"):
                    self.qlk_tif_path = file.path
                else:
                    data_tifs.append((file.name, file.path))
            elif name_upper.endswith(".PNG"):
                if name_upper.endswith("_QLK.PNG"):
                    self.quicklook_path = file.path
                elif name_upper.endswith("_THM.PNG"):
                    self.thumbnail_path = file.path
            elif name_upper.endswith(".JSON"):
                if "THUMBNAIL" in name_upper or name_upper.endswith("_QLK.JSON"):
                    continue
                json_candidates.append((file.name, file.path))

        self.tif_path = self._select_primary_tif(data_tifs)
        if self.tif_path is None or not json_candidates:
            return False

        self.md_path, self.scene_md_path = self._select_metadata_jsons(json_candidates, self.tif_path)
        if self.md_path is None:
            return False

        self._collect_extra_assets(data_tifs, json_candidates)
        return True
