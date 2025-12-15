import arcpy
from collections import defaultdict

INPUT_PLSS_LAYER = "https://gisgateway.williams.com/arcgis/rest/services/Hosted/ExcaliburToPLSS/FeatureServer/0"
OUTPUT_OVERLAP_LAYER = "https://gisgateway.williams.com/arcgis/rest/services/Hosted/ExcaliburOverlaps/FeatureServer/0"

def find_lease_overlaps_full_polygons(input_fc, output_fc):
    """
    Finds spatial intersections between specific lease types and outputs unique overlap polygons
    with information about all leases involved in each overlap.

    Scenario 1: COMPANY FEE UNLEASED intersecting with FEE, FEDERAL LEASE, or STATE LEASE
    Scenario 2: FEE, FEDERAL LEASE, or STATE LEASE intersecting with each other (excluding FEE-FEE)
    Scenario 3: Same lease types overlapping themselves (COMPANY FEE UNLEASED, FEDERAL LEASE, STATE LEASE)

    Parameters:
    input_fc: Path to the input feature class or layer
    output_fc: Path to the output feature class for overlap polygons
    """

    arcpy.AddMessage(f"Analyzing lease overlaps: {input_fc}")
    arcpy.AddMessage("=" * 80)

    # Define lease type groups
    company_fee_unleased = "COMPANY FEE UNLEASED"
    protected_leases = ["FEE", "FEDERAL LEASE", "STATE LEASE"]

    # Get the OID field and check for required fields
    oid_field = arcpy.Describe(input_fc).OIDFieldName
    field_names = [f.name for f in arcpy.ListFields(input_fc)]

    # Check for required fields
    required_fields = ["Lease_Type", "Lease_Code", "Tract_Code"]
    missing_fields = [f for f in required_fields if f not in field_names]
    if missing_fields:
        arcpy.AddError(f"Required fields missing: {', '.join(missing_fields)}")
        return None

    # Check for optional fields
    optional_fields = ["Lease_Name"]
    available_optional_fields = [f for f in optional_fields if f in field_names]
    if len(available_optional_fields) < len(optional_fields):
        missing = set(optional_fields) - set(available_optional_fields)
        arcpy.AddWarning(f"Optional fields missing: {', '.join(missing)}")

    # Read all polygons with their lease types
    arcpy.AddMessage("Reading polygons and lease types...")
    polygons = {}
    company_fee_oids = []
    protected_lease_oids = []

    # Build field list for cursor
    cursor_fields = [oid_field, "SHAPE@", "Lease_Type", "Lease_Code", "Tract_Code"] + available_optional_fields

    with arcpy.da.SearchCursor(input_fc, cursor_fields) as cursor:
        for row in cursor:
            oid = row[0]
            shape = row[1]
            Lease_Type = row[2]
            Lease_Code = row[3]
            Tract_Code = row[4]

            # Create unique identifier
            lease_id = f"{Lease_Code}_{Tract_Code}"

            polygons[oid] = {
                'shape': shape,
                'Lease_Type': Lease_Type,
                'Lease_Code': Lease_Code,
                'Tract_Code': Tract_Code,
                'lease_id': lease_id
            }

            # Store optional fields if they exist
            for i, field_name in enumerate(available_optional_fields):
                polygons[oid][field_name] = row[5 + i]

            if Lease_Type == company_fee_unleased:
                company_fee_oids.append(oid)
            elif Lease_Type in protected_leases:
                protected_lease_oids.append(oid)

    total_polygons = len(polygons)
    arcpy.AddMessage(f"Total polygons: {total_polygons}")
    arcpy.AddMessage(f"COMPANY FEE UNLEASED polygons: {len(company_fee_oids)}")
    arcpy.AddMessage(f"Lease polygons (FEE/FEDERAL/STATE): {len(protected_lease_oids)}")
    arcpy.AddMessage("")

    # Store unique overlap geometries with their lease information
    # Key: tuple of sorted lease_ids involved, Value: overlap info
    overlap_areas = {}

    arcpy.AddMessage("Finding overlaps...")
    scenario_counts = {"Scenario 1": 0, "Scenario 2": 0, "Scenario 3": 0}

    def add_overlap(oid1, oid2, scenario, intersection_geom):
        """Helper function to add an overlap to our tracking"""
        lease_id1 = polygons[oid1]['lease_id']
        lease_id2 = polygons[oid2]['lease_id']

        # Create a sorted tuple as key to ensure uniqueness
        lease_ids_key = tuple(sorted([lease_id1, lease_id2]))

        # If we've already seen this exact overlap geometry, we may need to merge
        # For now, we'll use the lease_ids as the key
        if lease_ids_key not in overlap_areas:
            overlap_areas[lease_ids_key] = {
                'geometry': intersection_geom,
                'leases': {
                    oid1: polygons[oid1],
                    oid2: polygons[oid2]
                },
                'scenarios': {scenario}
            }
        else:
            # Add this scenario to existing overlap
            overlap_areas[lease_ids_key]['scenarios'].add(scenario)

    # Scenario 1: COMPANY FEE UNLEASED vs Leases
    arcpy.AddMessage("Checking Scenario 1: COMPANY FEE UNLEASED vs FEE/FEDERAL/STATE...")
    for cfu_oid in company_fee_oids:
        cfu_shape = polygons[cfu_oid]['shape']
        for pl_oid in protected_lease_oids:
            pl_shape = polygons[pl_oid]['shape']

            # Check if they intersect (not just touch)
            if cfu_shape.overlaps(pl_shape) or cfu_shape.contains(pl_shape) or pl_shape.contains(cfu_shape):
                # Calculate intersection geometry to check area
                intersection = cfu_shape.intersect(pl_shape, 4)  # 4 = esriGeometryDimension (2D)
                if intersection and intersection.area > 0:
                    add_overlap(cfu_oid, pl_oid, 'Scenario 1', intersection)
                    scenario_counts["Scenario 1"] += 1

    # Scenario 2:  Leases vs each other (excluding FEE-FEE overlaps)
    arcpy.AddMessage("Checking Scenario 2: FEE/FEDERAL/STATE vs each other (excluding FEE-FEE)...")
    for i, pl_oid_1 in enumerate(protected_lease_oids):
        pl_shape_1 = polygons[pl_oid_1]['shape']
        Lease_Type_1 = polygons[pl_oid_1]['Lease_Type']

        for pl_oid_2 in protected_lease_oids[i+1:]:
            pl_shape_2 = polygons[pl_oid_2]['shape']
            Lease_Type_2 = polygons[pl_oid_2]['Lease_Type']

            # Skip FEE-FEE overlaps (common/logical business occurrence)
            # Also skip same-type overlaps (they belong in Scenario 3)
            if Lease_Type_1 == Lease_Type_2:
                continue

            # Check if they intersect (not just touch)
            if pl_shape_1.overlaps(pl_shape_2) or pl_shape_1.contains(pl_shape_2) or pl_shape_2.contains(pl_shape_1):
                # Calculate intersection geometry to check area
                intersection = pl_shape_1.intersect(pl_shape_2, 4)
                if intersection and intersection.area > 0:
                    add_overlap(pl_oid_1, pl_oid_2, 'Scenario 2', intersection)
                    scenario_counts["Scenario 2"] += 1

    # Scenario 3: Same lease type overlapping with itself
    arcpy.AddMessage("Checking Scenario 3: Same lease types overlapping with themselves...")

    # Check COMPANY FEE UNLEASED vs COMPANY FEE UNLEASED
    for i, cfu_oid_1 in enumerate(company_fee_oids):
        cfu_shape_1 = polygons[cfu_oid_1]['shape']
        for cfu_oid_2 in company_fee_oids[i+1:]:
            cfu_shape_2 = polygons[cfu_oid_2]['shape']

            if cfu_shape_1.overlaps(cfu_shape_2) or cfu_shape_1.contains(cfu_shape_2) or cfu_shape_2.contains(cfu_shape_1):
                intersection = cfu_shape_1.intersect(cfu_shape_2, 4)
                if intersection and intersection.area > 0:
                    add_overlap(cfu_oid_1, cfu_oid_2, 'Scenario 3', intersection)
                    scenario_counts["Scenario 3"] += 1

    # Check FEDERAL LEASE vs FEDERAL LEASE and STATE LEASE vs STATE LEASE
    Lease_Type_groups = {}
    for oid in protected_lease_oids:
        Lease_Type = polygons[oid]['Lease_Type']
        if Lease_Type != "FEE":  # Skip FEE leases
            if Lease_Type not in Lease_Type_groups:
                Lease_Type_groups[Lease_Type] = []
            Lease_Type_groups[Lease_Type].append(oid)

    for Lease_Type, oid_list in Lease_Type_groups.items():
        for i, oid_1 in enumerate(oid_list):
            shape_1 = polygons[oid_1]['shape']
            for oid_2 in oid_list[i+1:]:
                shape_2 = polygons[oid_2]['shape']

                if shape_1.overlaps(shape_2) or shape_1.contains(shape_2) or shape_2.contains(shape_1):
                    intersection = shape_1.intersect(shape_2, 4)
                    if intersection and intersection.area > 0:
                        add_overlap(oid_1, oid_2, 'Scenario 3', intersection)
                        scenario_counts["Scenario 3"] += 1

    # Report statistics
    arcpy.AddMessage("")
    arcpy.AddMessage("OVERLAP STATISTICS")
    arcpy.AddMessage("-" * 80)
    arcpy.AddMessage(f"Total overlap relationships found: {sum(scenario_counts.values())}")
    arcpy.AddMessage(f"  Scenario 1 overlaps: {scenario_counts['Scenario 1']}")
    arcpy.AddMessage(f"  Scenario 2 overlaps: {scenario_counts['Scenario 2']}")
    arcpy.AddMessage(f"  Scenario 3 overlaps: {scenario_counts['Scenario 3']}")
    arcpy.AddMessage(f"Total unique overlap areas: {len(overlap_areas)}")

    # Update feature service
    if overlap_areas:
        arcpy.AddMessage("")
        arcpy.AddMessage(f"Updating feature service: {output_fc}")

        # Truncate existing features
        arcpy.AddMessage("Truncating existing features...")
        arcpy.TruncateTable_management(output_fc)

        # Insert overlap polygon features
        arcpy.AddMessage("Writing overlap polygon features...")

        # Build field list for insert cursor
        insert_fields = ["SHAPE@", "Overlap_Area", "Lease_Count", "Lease_Codes",
                        "Tract_Codes", "Lease_Types"]
        if "lease_name" in available_optional_fields:
            insert_fields.append("Lease_Names")
        insert_fields.append("Scenarios")

        with arcpy.da.InsertCursor(output_fc, insert_fields) as cursor:
            for lease_ids_key, overlap_info in overlap_areas.items():
                geometry = overlap_info['geometry']
                leases = overlap_info['leases']
                scenarios = overlap_info['scenarios']

                # Collect information from all leases involved
                Lease_Codes = []
                Tract_Codes = []
                Lease_Types = []
                lease_names = []

                for oid, lease_data in leases.items():
                    Lease_Codes.append(lease_data['Lease_Code'])
                    Tract_Codes.append(lease_data['Tract_Code'])
                    Lease_Types.append(lease_data['Lease_Type'])
                    if "lease_name" in available_optional_fields:
                        lease_name = lease_data.get('lease_name', '')
                        if lease_name:
                            lease_names.append(lease_name)

                # Create comma-separated strings
                Lease_Codes_str = ", ".join(Lease_Codes)
                Tract_Codes_str = ", ".join(Tract_Codes)
                Lease_Types_str = ", ".join(Lease_Types)
                lease_names_str = ", ".join(lease_names) if lease_names else ""
                scenario_str = ", ".join(sorted(scenarios))

                # Build row values
                row_values = [
                    geometry,
                    geometry.area,
                    len(leases),
                    Lease_Codes_str,
                    Tract_Codes_str,
                    Lease_Types_str
                ]

                if "lease_name" in available_optional_fields:
                    row_values.append(lease_names_str)

                row_values.append(scenario_str)

                cursor.insertRow(row_values)

        arcpy.AddMessage(f"Successfully created {len(overlap_areas)} overlap polygon features")
        arcpy.AddMessage("")
        arcpy.AddMessage("OUTPUT FIELDS:")
        arcpy.AddMessage("  - Overlap_Area: Area of the overlap polygon")
        arcpy.AddMessage("  - Lease_Count: Number of leases involved in this overlap")
        arcpy.AddMessage("  - Lease_Codes: Comma-separated list of lease codes")
        arcpy.AddMessage("  - Tract_Codes: Comma-separated list of tract codes")
        arcpy.AddMessage("  - Lease_Types: Comma-separated list of lease types")
        if "lease_name" in available_optional_fields:
            arcpy.AddMessage("  - Lease_Names: Comma-separated list of lease names")
        arcpy.AddMessage("  - Scenarios: Which scenario(s) this overlap represents")
        arcpy.AddMessage("")
        arcpy.AddMessage("SCENARIO LEGEND:")
        arcpy.AddMessage("  Scenario 1: COMPANY FEE UNLEASED vs FEE/FEDERAL/STATE")
        arcpy.AddMessage("  Scenario 2: FEE/FEDERAL/STATE vs each other (excluding FEE-FEE)")
        arcpy.AddMessage("  Scenario 3: Same type overlapping (COMPANY FEE UNLEASED, FEDERAL, or STATE)")

    else:
        arcpy.AddMessage("")
        arcpy.AddMessage("No overlaps found! No output feature class created.")

    arcpy.AddMessage("=" * 80)

    return overlap_areas


if __name__ == "__main__":
    # Try to get parameters, fall back to defaults
    try:
        input_fc = arcpy.GetParameterAsText(0) or INPUT_PLSS_LAYER
        output_fc = arcpy.GetParameterAsText(1) or OUTPUT_OVERLAP_LAYER
    except:
        input_fc = INPUT_PLSS_LAYER
        output_fc = OUTPUT_OVERLAP_LAYER

    if not input_fc:
        arcpy.AddError("Please provide an input feature class")
    elif not output_fc:
        arcpy.AddError("Please provide an output feature class path")
    else:
        overlaps = find_lease_overlaps_full_polygons(input_fc, output_fc)
