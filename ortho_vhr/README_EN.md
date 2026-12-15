# VHR Orthorunners

Version 1.0.0 for QGIS 3.x, starting with QGIS 3.34. The plugin uses GDAL and Python from the QGIS installation.

## Install and choose a language

Use **Plugins → Manage and Install Plugins → Install from ZIP**. Open **VHR Orthorunners project** from the Raster toolbar. Select **Bahasa Indonesia** or **English**. To change the plugin language later, open **Options** from the panel or the **Raster → VHR Orthorunners** menu. Help and new project reports follow this selection.

## 1 Project

Select an output folder and add each scene's PAN and MS products. For Pléiades DIMAP products, pick the appropriate component XML and preserve the original package structure. Add an RPC sidecar only when the metadata cannot be read from the source image. Use a DEM that covers the scenes and confirm its vertical reference.

**The output CRS must be projected and use metres.** If no suitable CRS is set, the plugin suggests a UTM CRS from the first scene's RPC location. Check the proposed CRS for the full project, especially when scenes span UTM zones. Enter PAN and MS pixel sizes in metres. Set either value to 0 for GDAL to determine it automatically. Output pixel sizes are separate from the coordinate formats used for survey input and map previews.

Save the project as JSON to retain its settings and product links. Use **Save project report** to export an HTML document with the GCP/ICP distribution, cutlines, and a summary of ortho and pansharpened products.

## 2 Points and model

- Import surveyed XYZ points or add a point manually. Select the survey CRS and mark pixel positions in the source PAN or MS. GCPs constrain the model. ICPs provide independent checks.
- In multi-scene projects, find automatic tie points or load their CSV, visually inspect their distribution, and compute the block model before running orthorectification.
- Use **Test product CE90** to open the delivered GeoTIFF and mark independent ICPs on it. The TXT report includes horizontal RMSE and CE90. Enter the test area to assess the number of independent points. RPC residuals from the source-image model and CE90 measured on the output are separate results.

## 3 Products

1. **Clip area.** Draw a polygon or import a polygon shapefile with a valid CRS. Review the mask and the GCP/ICP overlay before applying it. Choose **Use full area** to clear the clip.
2. **Ortho and pansharpening.** Orthorectify PAN and MS, then pansharpen the resulting products if needed. You can set each output filename.
3. **Export and reorder bands.** Choose a delivered GeoTIFF and verify the source band descriptions before defining the output order. The first three selected slots are Red, Green, and Blue when exactly three bands are exported. **Prepare bands for mosaic** registers the reordered raster for that scene and product type. For example, select `1,2,3` for one scene and `3,2,1` for another when those sequences represent RGB.

## 4 Mosaic

1. **Sources and cutlines.** Select the product type and scenes. Create the cutline GeoPackage for the current source rasters. Recreate the cutline if the registered source rasters change.
2. **Edit cutlines.** Open **Reshape · MS** or **Reshape · PAN**. Start and finish the sketch on the same cyan boundary and right-click to apply it to both adjacent polygons. Save the cutline edits. PAN preview follows the visible area when you zoom.
3. **Preview and export.** Preview the mosaic and use a blending radius for the seam. Color balancing derives per-band factors from overlaps. Leave the export band order blank to keep the order prepared in step 3. Enter a sequence to reorder the final export.

Validate the actual outputs against independent control and inspect seam quality in overlaps. Band names and wavelength metadata depend on the source product.
