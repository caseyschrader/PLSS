import arcpy
import csv
import os
import datetime
import re
from collections import defaultdict

# Get parameters
csv_path = arcpy.GetParameterAsText(0)
output_fc = arcpy.GetParameterAsText(1)
append_mode = arcpy.GetParameterAsText(2)

arcpy.env.overwriteOutput = True

# Define PLSS layer URLs by state
PLSS_LAYERS = {
    'WYOMING': "https://services.wygisc.org/hostgis/rest/services/GeoHub/BLMPLSSQuarterQuarterSections/MapServer/0",
    'COLORADO': "https://gis.blm.gov/coarcgis/rest/services/cadastral/BLM_CO_PLSS/MapServer/3"
}
arcpy.AddMessage(f"PLSS layers configured:")
arcpy.AddMessage(f"  Wyoming: {PLSS_LAYERS['WYOMING']}")
arcpy.AddMessage(f"  Colorado: {PLSS_LAYERS['COLORADO']}")

MERIDIAN_MAP = {
    'WYOMING': ('WY', '06'),
    'COLORADO': ('CO', '06'),  # Primary meridian, with fallbacks to 23 and 31
    'UTAH': ('UT', '22'),
    'MONTANA': ('MT', '02'),
}

def parse_aliquot(aliquot_str):
    """
    Parse aliquot string and return type and label.
    Returns: (type, label, is_lot)
    
    Examples:
        'SW/4NW/4' -> ('aliquot', 'SWNW', False)
        'LOT 4 (30.67)' -> ('lot', '4', True)
        'S/2' -> ('aliquot', 'S2', False)
    """
    aliquot_str = aliquot_str.strip()
    
    # Check if it's a lot
    lot_match = re.match(r'LOT\s+(\d+)', aliquot_str, re.IGNORECASE)
    if lot_match:
        return ('lot', lot_match.group(1), True)
    
    # Regular aliquot - remove fractions and spaces
    cleaned = aliquot_str.replace('/4', '').replace('/2', '').replace(' ', '').strip()
    result = ''
    for char in cleaned:
        if char in ['N', 'S', 'E', 'W']:
            result += char
        elif char.isdigit():
            result += char
    
    return ('aliquot', result, False)

def convert_plss_to_qq(plss_string):
    """
    Convert PLSS aliquot description to quarter-quarter section codes.
    
    Examples:
        "E/2SW/4" -> ["NESW", "SESW"]
        "SE/4" -> ["NWSE", "NESE", "SWSE", "SESE"]  # All children of SE/4
        "SW/4SE/4" -> ["SWSE"]  # SW quarter of SE quarter
        "SE/4SW/4" -> ["SESW"]  # SE quarter of SW quarter
        "W/2" -> ["NWNW", "NENW", "SWNW", "SENW", "NWSW", "NESW", "SWSW", "SESW"]  # All children of NW/4 and SW/4
        "LOT3" -> ["L3"]
        "N/2" -> ["NWNW", "NENW", "SWNW", "SENW", "NWNE", "NENE", "SWNE", "SENE"]
    """
    if not plss_string or not plss_string.strip():
        return []
    
    segments = [s.strip() for s in plss_string.split("|") if s.strip()]
    qq_codes = []
    
    base_map = {
        "NW/4": ["NWNW", "NENW", "SWNW", "SENW"],
        "NE/4": ["NWNE", "NENE", "SWNE", "SENE"],
        "SW/4": ["NWSW", "NESW", "SWSW", "SESW"],
        "SE/4": ["NWSE", "NESE", "SWSE", "SESE"]
    }
    
    section_halves_map = {
        "N/2": ["NW/4", "NE/4"],
        "S/2": ["SW/4", "SE/4"],
        "E/2": ["NE/4", "SE/4"],
        "W/2": ["NW/4", "SW/4"]
    }
    
    for segment in segments:
        segment = segment.strip()
        if not segment:
            continue
        
        # Handle lots
        lot_match = re.match(r'LOT\s*(\d+)', segment, re.IGNORECASE)
        if lot_match:
            lot_number = lot_match.group(1)
            qq_codes.append(f"L{lot_number}")
            continue
        
        # Tokenize by finding complete tokens like "E/2", "SW/4", "NW/4"
        # Use regex to find all tokens that match pattern: letters/numbers
        tokens = re.findall(r'[A-Z]+\/\d+', segment.upper())
        
        # Find quarters and fractions
        quarters = [t for t in tokens if t.endswith("/4")]
        fractions = [t for t in tokens if t.endswith("/2")]
        
        if not quarters and not fractions:
            continue  # Skip invalid tokens
        
        # Handle section halves only (no quarters specified)
        if not quarters and fractions:
            # Start with all quarters
            active_quarters = ["NW/4", "NE/4", "SW/4", "SE/4"]
            
            # Apply first fraction to determine which quarters
            if fractions[0] == "N/2":
                active_quarters = ["NW/4", "NE/4"]
            elif fractions[0] == "S/2":
                active_quarters = ["SW/4", "SE/4"]
            elif fractions[0] == "E/2":
                active_quarters = ["NE/4", "SE/4"]
            elif fractions[0] == "W/2":
                active_quarters = ["NW/4", "SW/4"]
            
            # Get QQ codes for active quarters
            all_qq = []
            for q in active_quarters:
                if q in base_map:
                    all_qq.extend(base_map[q])
            
            # Apply remaining fractions to the QQ codes within each quarter
            # Each quarter contributes 4 QQ codes, so we process in groups of 4
            if len(fractions) > 1:
                result_qq = []
                num_quarters = len(active_quarters)
                for q_idx in range(num_quarters):
                    quarter_qq = all_qq[q_idx*4:(q_idx+1)*4]  # 4 QQ codes for this quarter
                    current_set = quarter_qq
                    
                    # Apply remaining fractions
                    for fraction in fractions[1:]:
                        if fraction == "N/2":
                            # North half: first 2 positions [0,1]
                            current_set = current_set[:2]
                        elif fraction == "S/2":
                            # South half: last 2 positions [2,3]
                            current_set = current_set[2:]
                        elif fraction == "E/2":
                            # East half: positions 1,3 [1,3]
                            current_set = [current_set[1], current_set[3]]
                        elif fraction == "W/2":
                            # West half: positions 0,2 [0,2]
                            current_set = [current_set[0], current_set[2]]
                    
                    result_qq.extend(current_set)
                qq_codes.extend(result_qq)
            else:
                # Only one fraction, just get all QQ codes for active quarters
                qq_codes.extend(all_qq)
            continue
        
        # Get the parent quarter (last one is the parent in PLSS notation)
        # e.g., "SW/4SE/4" means "SW quarter of SE quarter" → SWSE
        # e.g., "SE/4SW/4" means "SE quarter of SW quarter" → SESW
        if not quarters:
            continue
        
        parent_quarter = quarters[-1]  # Last quarter is the parent
        if parent_quarter not in base_map:
            continue
        
        qq_list = base_map[parent_quarter].copy()
        
        # Apply fractions in order to narrow down the QQ codes
        current_set = qq_list
        for fraction in fractions:
            if len(current_set) < 2:
                # If we've already reduced the set too much, we can't apply more fractions
                break
            if fraction == "N/2":
                # North half: first two (NW and NE positions)
                if len(current_set) >= 2:
                    current_set = [current_set[0], current_set[1]]
            elif fraction == "S/2":
                # South half: last two (SW and SE positions)
                if len(current_set) >= 4:
                    current_set = [current_set[2], current_set[3]]
            elif fraction == "E/2":
                # East half: positions 1 and 3 (NE and SE)
                if len(current_set) >= 4:
                    current_set = [current_set[1], current_set[3]]
                elif len(current_set) == 2:
                    # If already reduced to 2 elements, E/2 means the second one (index 1)
                    current_set = [current_set[1]]
            elif fraction == "W/2":
                # West half: positions 0 and 2 (NW and SW)
                if len(current_set) >= 4:
                    current_set = [current_set[0], current_set[2]]
                elif len(current_set) == 2:
                    # If already reduced to 2 elements, W/2 means the first one (index 0)
                    current_set = [current_set[0]]
        
        # Handle nested quarters (e.g., SW/4SE/4 means SW quarter of SE quarter)
        # The first quarter is the nested one within the parent
        if len(quarters) > 1:
            nested_quarter = quarters[0]  # First quarter is nested within the parent
            position_map = {
                "NW/4": 0,  # First position
                "NE/4": 1,  # Second position
                "SW/4": 2,  # Third position
                "SE/4": 3   # Fourth position
            }
            if nested_quarter in position_map:
                pos = position_map[nested_quarter]
                if pos < len(current_set):
                    current_set = [current_set[pos]]
        
        # Only add if we have valid QQ codes
        if current_set:
            qq_codes.extend(current_set)
    
    # Deduplicate and sort
    qq_codes = sorted(list(set(qq_codes)))
    return qq_codes

def get_parent_subdivision(aliquot_label):
    """
    Get parent subdivision for hierarchical matching.
    
    Examples:
        'SWNW' -> ['SW', 'NW']  # Try SW/4 of NW/4, then just NW/4
        'NENE' -> ['NE', 'NE']
        'S2' -> ['S2']
        'NW' -> []
    """
    if len(aliquot_label) <= 2:
        return []
    
    # For 4-character aliquots like SWNW, try intermediate steps
    parents = []
    if len(aliquot_label) == 4:
        # Try the second half first (e.g., NW from SWNW)
        parents.append(aliquot_label[2:])
    elif len(aliquot_label) > 2:
        # For longer subdivisions, progressively strip from the front
        for i in range(len(aliquot_label) - 2, 0, -2):
            parents.append(aliquot_label[i:])
    
    return parents

def build_plss_ids(state_abbr, meridian, twp_num, twp_dir, rng_num, rng_dir, section, aliquot_label):
    """Build PLSS ID strings matching the actual format.
    
    Format: STATE + MERIDIAN + TWP + "0" + TWP_DIR + RNG + "0" + RNG_DIR + "0"
    Example: WY060180N1110W0 = WY + 06 + 018 + 0 + N + 111 + 0 + W + 0
    """
    plssid = f"{state_abbr}{meridian}{int(twp_num):03d}0{twp_dir}{int(rng_num):03d}0{rng_dir}0"
    frstdivid_base = plssid
    return plssid, frstdivid_base

def chunk_list(items, size=900):
    """Yield successive chunks from items."""
    chunk = []
    for item in items:
        chunk.append(item)
        if len(chunk) == size:
            yield chunk
            chunk = []
    if chunk:
        yield chunk

def build_section_code_variants(*values):
    """
    Build a list of normalized section codes from provided values.
    Handles numeric strings, padded values, and uppercase text.
    """
    variants = []
    seen = set()
    
    for value in values:
        if value is None:
            continue
        if isinstance(value, (int, float)):
            str_val = f"{int(value)}"
        else:
            str_val = str(value).strip()
        
        if not str_val:
            continue
        upper_val = str_val.upper()
        if upper_val in ("<NULL>", "NULL"):
            continue
        
        candidate_list = [upper_val]
        
        digits_only = ''.join(ch for ch in upper_val if ch.isdigit())
        if digits_only:
            candidate_list.append(digits_only)
            candidate_list.append(f"{int(digits_only):02d}")
        elif upper_val.isalpha():
            # include padded version for alpha strings interpreted as hex-like (if needed later)
            try:
                candidate_list.append(f"{int(upper_val, 36):02d}")
            except ValueError:
                pass
        
        for candidate in candidate_list:
            if candidate and candidate not in seen:
                seen.add(candidate)
                variants.append(candidate)
    
    return variants

def build_field_clause(dataset, field_name, value):
    """Utility to build a field = value clause; fall back to raw field name if delimiters fail."""
    if value is None or value == '':
        return None
    try:
        delim = arcpy.AddFieldDelimiters(dataset, field_name)
    except Exception:
        delim = field_name
    else:
        if delim.startswith('"') and delim.endswith('"'):
            # Some datasources choke on quoted identifiers; fall back to raw
            delim = field_name
    if isinstance(value, str):
        safe_val = value.replace("'", "''")
        return f"{delim} = '{safe_val}'"
    return f"{delim} = {value}"

def create_plss_subset(plss_layer, area_filters):
    """
    Create an in-memory subset of the PLSS layer limited to needed township/range combos.
    Works with both cadastral (has STATEABBR/PRINMERCD fields) and QQ (PLSSID-based) layers.
    """
    if not area_filters:
        return None
    
    arcpy.AddMessage(f"Creating PLSS subset for {len(area_filters)} township-range combinations (python filter)...")
    
    import time
    
    # Try to list fields directly from the source first
    layer_fields = []
    layer_source = None
    temp_layer_name = None
    
    try:
        # Try direct field listing from the original layer/service
        layer_fields = [f.name.upper() for f in arcpy.ListFields(plss_layer)]
        layer_source = plss_layer
        arcpy.AddMessage(f"Successfully listed {len(layer_fields)} fields from PLSS source")
    except Exception as e1:
        arcpy.AddMessage(f"Could not list fields directly from source: {str(e1)}")
        
        # If direct listing fails, try creating a feature layer
        temp_layer_name = "plss_work_layer_" + str(int(time.time()))
        try:
            # Use MakeFeatureLayer with a unique name
            result = arcpy.management.MakeFeatureLayer(plss_layer, temp_layer_name)
            work_layer = result.getOutput(0)
            
            # Now try to list fields from the created layer using the name, not the object
            try:
                layer_fields = [f.name.upper() for f in arcpy.ListFields(temp_layer_name)]
                layer_source = temp_layer_name
                arcpy.AddMessage(f"Listed {len(layer_fields)} fields from feature layer '{temp_layer_name}'")
            except:
                # If that fails, try with the result object
                layer_fields = [f.name.upper() for f in arcpy.ListFields(work_layer)]
                layer_source = work_layer
                arcpy.AddMessage(f"Listed {len(layer_fields)} fields from feature layer object")
                
        except Exception as e2:
            arcpy.AddError(f"Could not create feature layer or list fields: {str(e2)}")
            return None
    
    # Check available fields to determine layer type
    if not layer_fields:
        arcpy.AddError("No fields found in PLSS layer")
        return None
        
    arcpy.AddMessage(f"Available fields in PLSS layer: {', '.join(sorted(layer_fields)[:20])}...")
    
    has_standard_fields = all(f in layer_fields for f in ['STATEABBR', 'PRINMERCD', 'TWNSHPNO', 'TWNSHPDIR', 'RANGENO', 'RANGEDIR'])
    has_plssid = 'PLSSID' in layer_fields
    
    if not has_plssid:
        arcpy.AddWarning("PLSS layer missing PLSSID field - cannot filter effectively.")
        arcpy.AddMessage(f"Fields found: {', '.join(layer_fields)}")
        return None
    
    # Build needed PLSSID prefixes from area_filters
    needed_plssid_prefixes = set()
    needed_keys = set()
    for (state, meridian, twp_num, twp_dir, rng_num, rng_dir) in area_filters:
        # Build PLSSID: STATE + MERIDIAN + TWP + "0" + TWP_DIR + RNG + "0" + RNG_DIR + "0"
        state_abbr_map = {'WYOMING': 'WY', 'COLORADO': 'CO', 'UTAH': 'UT', 'MONTANA': 'MT'}
        state_abbr = state_abbr_map.get(state.upper(), state[:2].upper())
        meridian_str = f"{int(meridian):02d}"
        twp_str = f"{int(twp_num):03d}"
        rng_str = f"{int(rng_num):03d}"
        plssid_prefix = f"{state_abbr}{meridian_str}{twp_str}0{twp_dir.upper()}{rng_str}0{rng_dir.upper()}0"
        needed_plssid_prefixes.add(plssid_prefix)
        
        if has_standard_fields:
            needed_keys.add((state_abbr, int(meridian), int(twp_num), twp_dir.upper(), int(rng_num), rng_dir.upper()))
    
    arcpy.AddMessage(f"Looking for PLSSID prefixes: {list(needed_plssid_prefixes)[:5]}...")
    
    # Create output feature class
    subset_name = arcpy.CreateUniqueName("plss_subset", "in_memory")
    
    # Get spatial reference from source
    try:
        sr = arcpy.Describe(layer_source).spatialReference
    except:
        sr = None
    
    plss_subset = arcpy.management.CreateFeatureclass(
        "in_memory", 
        subset_name.split("\\")[-1],
        "POLYGON", 
        template=layer_source,
        spatial_reference=sr
    ).getOutput(0)
    
    # Get all fields from template (using original case)
    template_fields = [f.name for f in arcpy.ListFields(plss_subset) if f.type not in ['OID', 'Geometry']]
    fields = ['SHAPE@'] + template_fields
    
    arcpy.AddMessage(f"Copying features with fields: {', '.join(fields[:10])}...")
    
    matched_count = 0
    total_checked = 0
    
    # Get field index for PLSSID (needed for logging)
    field_names_upper = [f.upper() for f in fields]
    plssid_idx = field_names_upper.index('PLSSID') if 'PLSSID' in field_names_upper else -1
    
    if plssid_idx < 0:
        arcpy.AddError("PLSSID field not found in field list")
        return None
    
    # Build WHERE clause to filter at service level using LIKE for PLSSID prefixes
    # For large datasets, batch the queries to avoid huge OR clauses that are slow
    prefix_list = list(needed_plssid_prefixes)
    batch_size = 10  # Process # prefixes at a time to avoid huge WHERE clauses
    
    arcpy.AddMessage(f"Filtering {len(prefix_list)} PLSSID prefixes in batches of {batch_size}...")
    
    # Create a filtered layer using batched WHERE clauses
    filtered_layer_name = "plss_filtered_" + str(int(time.time()))
    try:
        # First, create a base feature layer if we don't have one
        if not (temp_layer_name and layer_source == temp_layer_name):
            base_layer_name = "plss_base_" + str(int(time.time()))
            base_layer = arcpy.management.MakeFeatureLayer(layer_source, base_layer_name)
            base_layer_source = base_layer.getOutput(0)
        else:
            base_layer_source = temp_layer_name
            base_layer_name = None
        
        # Process in batches
        all_matched_plssids = set()  # Track which PLSSIDs we've already matched
        total_filtered = 0
        
        for batch_start in range(0, len(prefix_list), batch_size):
            batch_end = min(batch_start + batch_size, len(prefix_list))
            batch_prefixes = prefix_list[batch_start:batch_end]
            
            # Build WHERE clause for this batch
            where_clauses = []
            for prefix in batch_prefixes:
                # Escape single quotes in prefix
                safe_prefix = prefix.replace("'", "''")
                where_clauses.append(f"PLSSID LIKE '{safe_prefix}%'")
            
            where_clause = " OR ".join(where_clauses)
            
            if batch_start == 0:
                arcpy.AddMessage(f"Filtering with WHERE clause (batch 1/{((len(prefix_list)-1)//batch_size)+1}): {where_clause[:100]}...")
            
            # Apply selection to base layer
            try:
                arcpy.management.SelectLayerByAttribute(base_layer_source, "NEW_SELECTION", where_clause)
                batch_count = int(arcpy.management.GetCount(base_layer_source)[0])
                total_filtered += batch_count
                
                if batch_count > 0:
                    # Copy all matching features (we need all sections/QQ sections for each PLSSID)
                    batch_processed = 0
                    batch_added = 0
                    with arcpy.da.InsertCursor(plss_subset, fields) as insert_cur:
                        with arcpy.da.SearchCursor(base_layer_source, fields) as search_cur:
                            for row in search_cur:
                                batch_processed += 1
                                # Show progress for large batches
                                if batch_processed % 500 == 0:
                                    arcpy.AddMessage(f"    Processing batch {batch_start//batch_size + 1}: {batch_processed}/{batch_count} features...")
                                
                                # Add all features - we need them all for matching
                                insert_cur.insertRow(row)
                                batch_added += 1
                                matched_count += 1
                                
                                # Track unique PLSSIDs for logging
                                plssid_val = row[plssid_idx] if plssid_idx >= 0 else None
                                if plssid_val and plssid_val not in all_matched_plssids:
                                    all_matched_plssids.add(plssid_val)
                                    if len(all_matched_plssids) <= 5:
                                        arcpy.AddMessage(f"  Matched PLSSID: {plssid_val}")
                                
                    if batch_processed > 500:
                        arcpy.AddMessage(f"    Completed batch {batch_start//batch_size + 1}: added {batch_added} features ({batch_processed} total in selection)")
                
                if (batch_start // batch_size + 1) % 10 == 0:
                    arcpy.AddMessage(f"  Processed {batch_start + len(batch_prefixes)}/{len(prefix_list)} prefixes, {matched_count} features matched so far...")
                    
            except Exception as batch_error:
                arcpy.AddWarning(f"Error processing batch {batch_start//batch_size + 1}: {str(batch_error)}")
                continue
        
        # Clean up base layer if we created it
        if base_layer_name:
            try:
                arcpy.management.Delete(base_layer_name)
            except:
                pass
    
        arcpy.AddMessage(f"Filtered to {matched_count} unique features matching PLSSID prefixes")
        
        if matched_count == 0:
            arcpy.AddWarning("No features matched the PLSSID prefixes")
            return plss_subset
    
    except Exception as e:
        arcpy.AddWarning(f"Could not use batched WHERE clause filtering: {str(e)}. Falling back to iteration.")
        # Fallback to original method if WHERE clause fails (plssid_idx already defined above)
        matched_count = 0
        total_checked = 0
        with arcpy.da.InsertCursor(plss_subset, fields) as insert_cur:
            with arcpy.da.SearchCursor(layer_source, fields) as search_cur:
                for row in search_cur:
                    total_checked += 1
                    if total_checked % 10000 == 0:
                        arcpy.AddMessage(f"  Checked {total_checked} features, matched {matched_count} so far...")
                    
                    if plssid_idx >= 0 and row[plssid_idx]:
                        plssid = str(row[plssid_idx])
                        if any(plssid.startswith(prefix) for prefix in needed_plssid_prefixes):
                            insert_cur.insertRow(row)
                            matched_count += 1
    
    count = int(arcpy.management.GetCount(plss_subset)[0])
    arcpy.AddMessage(f"PLSS subset created with {count} features (matched {matched_count}).")
    
    # Clean up temporary layer if created
    if temp_layer_name:
        try:
            arcpy.management.Delete(temp_layer_name)
        except:
            pass
    
    return plss_subset

def extract_section_from_frstdivid(frstdivid):
    """Extract section number from FRSTDIVID (e.g., WY060180N1110W0SN020 -> 2, SN200 -> 20)."""
    if not frstdivid:
        return None
    # Look for SN followed by digits
    import re
    match = re.search(r'SN(\d+)', str(frstdivid))
    if match:
        section_str = match.group(1)
        # Format is SN + 3 digits where trailing 0 indicates single-digit section
        # SN020 = section 2 (drop trailing 0: 020 -> 02 -> 2)
        # SN200 = section 20 (drop trailing 0: 200 -> 20)
        # SN120 = section 12 (no trailing 0, all digits: 120 -> 12, but 120 > 36, so try dropping last digit if it's 0)
        if len(section_str) == 3:
            # If last digit is 0, drop it (trailing zero)
            if section_str[2] == '0':
                section_num = int(section_str[:2])
            else:
                # Last digit is not 0, try interpreting as-is
                section_num = int(section_str)
                # If > 36, it's invalid for PLSS (sections are 1-36)
                # Could be a data issue, but we'll return as-is
        else:
            section_num = int(section_str)
        
        if 1 <= section_num <= 36:
            return str(section_num)
        # Otherwise return as-is (might be data issue)
        return section_str
    return None

def build_plss_index(plss_subset):
    """
    Build an in-memory index of PLSS geometries keyed by (PLSSID, section_code, label).
    Works with both cadastral (FRSTDIVNO/FRSTDIVLAB) and QQ (FRSTDIVID) layer structures.
    Returns (lookup_dict, section_geometries).
    """
    lookup = defaultdict(list)
    section_geoms = {}
    
    if not plss_subset:
        return lookup, section_geoms
    
    # Try QQ layer structure first (FRSTDIVID), fall back to cadastral (FRSTDIVNO/FRSTDIVLAB)
    field_list = ['SHAPE@', 'PLSSID', 'FRSTDIVID', 'FRSTDIVNO', 'FRSTDIVLAB', 'SECDIVLAB', 'GOVLOT', 'SECDIVNO']
    available_fields = [f for f in field_list if f in [field.name for field in arcpy.ListFields(plss_subset)]]
    
    fields = ['SHAPE@', 'PLSSID']
    if 'FRSTDIVID' in available_fields:
        fields.append('FRSTDIVID')
    if 'FRSTDIVNO' in available_fields:
        fields.append('FRSTDIVNO')
    if 'FRSTDIVLAB' in available_fields:
        fields.append('FRSTDIVLAB')
    if 'SECDIVLAB' in available_fields:
        fields.append('SECDIVLAB')
    if 'GOVLOT' in available_fields:
        fields.append('GOVLOT')
    if 'SECDIVNO' in available_fields:
        fields.append('SECDIVNO')
    
    with arcpy.da.SearchCursor(plss_subset, fields) as cur:
        for row in cur:
            geom = row[0]
            plssid = row[1]
            if not geom or not plssid:
                continue
            
            # Extract section code
            frstdivid = row[fields.index('FRSTDIVID')] if 'FRSTDIVID' in fields else None
            frstdivno = row[fields.index('FRSTDIVNO')] if 'FRSTDIVNO' in fields else None
            frstdivlab = row[fields.index('FRSTDIVLAB')] if 'FRSTDIVLAB' in fields else None
            
            if frstdivid:
                # QQ layer: extract section from FRSTDIVID
                section_num = extract_section_from_frstdivid(frstdivid)
                section_codes = build_section_code_variants(section_num, None) if section_num else [None]
            else:
                # Cadastral layer: use FRSTDIVNO/FRSTDIVLAB
                section_codes = build_section_code_variants(frstdivno, frstdivlab)
            
            if not section_codes:
                section_codes = [None]
            
            secdivlab = row[fields.index('SECDIVLAB')] if 'SECDIVLAB' in fields else None
            govlot = row[fields.index('GOVLOT')] if 'GOVLOT' in fields else None
            secdivno = row[fields.index('SECDIVNO')] if 'SECDIVNO' in fields else None
            
            # Handle aliquot labels
            sec_label_raw = (secdivlab or '').strip()
            sec_label_key = sec_label_raw.upper() if sec_label_raw else ''
            
            # Handle lots - check SECDIVLAB for "L X" format, or use GOVLOT/SECDIVNO
            lot_label_raw = ''
            if sec_label_raw and sec_label_raw.upper().startswith('L'):
                # Extract lot number from "L 7" or "L7" format
                import re
                lot_match = re.search(r'L\s*(\d+)', sec_label_raw, re.IGNORECASE)
                if lot_match:
                    lot_label_raw = lot_match.group(1)
            elif govlot:
                lot_label_raw = str(govlot).strip()
            elif secdivno and secdivlab and secdivlab.upper().startswith('L'):
                lot_label_raw = str(secdivno).strip()
            
            lot_label_key = f"LOT_{lot_label_raw.upper()}" if lot_label_raw else ''
            
            # Also create QQ format lot key (e.g., "L7" from "L 7" or "LOT 7")
            qq_lot_key = ''
            if lot_label_raw:
                qq_lot_key = f"L{lot_label_raw.upper()}"
            
            for section_code in section_codes:
                section_key = (plssid, section_code)
                
                # Index by aliquot label (if not a lot)
                if sec_label_key and not lot_label_key:
                    lookup[(plssid, section_code, sec_label_key)].append((geom, sec_label_raw or sec_label_key))
                
                # Index by lot label (standard format)
                if lot_label_key:
                    lookup[(plssid, section_code, lot_label_key)].append((geom, f"LOT {lot_label_raw}"))
                
                # Also index by QQ format lot (e.g., "L7")
                if qq_lot_key:
                    lookup[(plssid, section_code, qq_lot_key)].append((geom, f"LOT {lot_label_raw}"))
                
                # Build section-level geometry
                if section_key in section_geoms:
                    section_geoms[section_key] = section_geoms[section_key].union(geom)
                else:
                    section_geoms[section_key] = geom
    
    arcpy.AddMessage(f"Built PLSS lookup index with {len(lookup)} keys across {len(section_geoms)} sections.")
    return lookup, section_geoms

def try_match_aliquot(plss_lookup, section_geoms, plssid, section_codes,
                      aliquot_type, aliquot_label, match_attempts):
    """
    Try to match a single aliquot using the in-memory PLSS lookup.
    Returns: (geometries, labels, method_used)
    """
    geometries = []
    matched_labels = []
    
    candidates = []
    
    if aliquot_type == 'lot':
        # For lots, try multiple formats
        # QQ code might be "L3", lookup has "LOT_3"
        lot_label_upper = aliquot_label.upper()
        if lot_label_upper.startswith('L'):
            # Extract number from "L3" -> "3"
            lot_num_match = re.search(r'L\s*(\d+)', lot_label_upper)
            if lot_num_match:
                lot_num = lot_num_match.group(1)
                candidates.append((lot_num, "Exact Lot Match", True))
            # Also try the full "L3" format
            candidates.append((lot_label_upper, "Exact Lot Match (QQ format)", True))
        else:
            candidates.append((lot_label_upper, "Exact Lot Match", True))
    else:
        # For QQ aliquot codes (e.g., "NESE", "SWNW")
        # Try without 'A' prefix first (SECDIVLAB format)
        candidates.append((aliquot_label.upper(), "Exact Match", False))
        # Also try with 'A' prefix in case the layer uses that format
        if not aliquot_label.upper().startswith('A'):
            candidates.append((f"A{aliquot_label.upper()}", "Exact Match (with A prefix)", False))
        # Also try parent subdivisions for QQ codes
        parent_labels = get_parent_subdivision(aliquot_label)
        for parent_label in parent_labels:
            candidates.append((parent_label.upper(), f"Parent Match ({parent_label})", False))
            # Try with 'A' prefix for parent labels too
            if not parent_label.upper().startswith('A'):
                candidates.append((f"A{parent_label.upper()}", f"Parent Match ({parent_label} with A)", False))
    
    if not section_codes:
        section_codes = [None]
    elif None not in section_codes:
        section_codes = section_codes + [None]
    
    # Try None section code first (most flexible)
    section_code_list = [None] + [sc for sc in section_codes if sc is not None]
    
    for section_code in section_code_list:
        for label_key, method, is_lot in candidates:
            full_key = (plssid, section_code, f"LOT_{label_key}" if is_lot else label_key)
            match_attempts.append(f"{plssid}|{section_code}|{label_key}")
            if full_key in plss_lookup:
                for geom, label in plss_lookup[full_key]:
                    geometries.append(geom)
                    matched_labels.append(label)
                if geometries:
                    return geometries, matched_labels, method
    
    # Section fallback
    for section_code in section_codes:
        section_geom = section_geoms.get((plssid, section_code))
        if section_geom:
            match_attempts.append(f"{plssid}|{section_code}|SECTION")
            return [section_geom], [f"Section {section_code or 'Unknown'}"], "Section Fallback"
    
    return geometries, matched_labels, "No Match"

# Read CSV header FIRST to get all column names for output
csv_columns = []
with open(csv_path, 'r', encoding='utf-8-sig') as f:
    reader = csv.DictReader(f)
    csv_columns = list(reader.fieldnames) if reader.fieldnames else []

# Store CSV columns globally for later use
globals()['csv_columns'] = csv_columns
arcpy.AddMessage(f"Found {len(csv_columns)} columns in CSV: {', '.join(csv_columns[:10])}...")

# Check if output exists
output_exists = arcpy.Exists(output_fc)

if output_exists:
    arcpy.AddMessage(f"Output feature class exists: {output_fc}")
    if append_mode == "TRUNCATE_APPEND":
        arcpy.AddMessage("Truncating existing features...")
        arcpy.management.TruncateTable(output_fc)
    elif append_mode == "CREATE_NEW":
        arcpy.AddMessage("Deleting and recreating feature class...")
        arcpy.management.Delete(output_fc)
        output_exists = False
    elif append_mode == "APPEND":
        arcpy.AddMessage("Appending to existing features...")
else:
    arcpy.AddMessage(f"Output feature class does not exist. Creating: {output_fc}")

# Create feature class if needed
if not output_exists or append_mode == "CREATE_NEW":
    spatial_ref = arcpy.Describe(plss_layer).spatialReference
    output_workspace = os.path.dirname(output_fc)
    output_name = os.path.basename(output_fc)
    
    arcpy.management.CreateFeatureclass(
        out_path=output_workspace,
        out_name=output_name,
        geometry_type="POLYGON",
        spatial_reference=spatial_ref
    )
    
    # Add all CSV columns first (skip if they already exist)
    existing_fields = [f.name for f in arcpy.ListFields(output_fc)]
    for col_name in csv_columns:
        if col_name and col_name not in existing_fields:
            # Determine field type and length based on column name or default to TEXT
            field_length = 255  # Default length
            if 'Code' in col_name:
                field_length = 500
            elif 'LegalDesc' in col_name or 'Legal' in col_name:
                field_length = 1000  # Legal descriptions can be very long
            elif 'Description' in col_name or 'Desc' in col_name:
                field_length = 1000  # Descriptions can be long
            elif 'Name' in col_name:
                field_length = 255
            elif 'Date' in col_name:
                try:
                    arcpy.management.AddField(output_fc, col_name, "DATE")
                    continue
                except:
                    pass
            try:
                arcpy.management.AddField(output_fc, col_name, "TEXT", field_length=field_length)
            except Exception as e:
                arcpy.AddWarning(f"Could not add field {col_name}: {str(e)}")
    
    # Add custom fields
    custom_fields = [
        ("Section", "TEXT", 10),
        ("Township", "TEXT", 10),
        ("Range", "TEXT", 10),
        ("State", "TEXT", 20),
        ("Match_Method", "TEXT", 255),
        ("Match_Quality", "TEXT", 50),
        ("Process_Date", "DATE", None),
        ("Debug_Info", "TEXT", 500)
    ]
    
    for field_name, field_type, field_length in custom_fields:
        if field_name not in existing_fields:
            if field_type == "DATE":
                arcpy.management.AddField(output_fc, field_name, field_type)
            else:
                arcpy.management.AddField(output_fc, field_name, field_type, field_length=field_length)
    
    arcpy.AddMessage("Feature class created and fields added.")

# Process data
process_date = datetime.datetime.now()
stats = {
    'total': 0, 
    'skipped': 0, 
    'exact_match': 0, 
    'parent_match': 0, 
    'section_fallback': 0,
    'no_match': 0, 
    'errors': 0
}
failed_matches = []
match_quality_counts = {}

arcpy.AddMessage(f"\nProcessing CSV: {csv_path}")
arcpy.AddMessage("=" * 80)

import time
start_time = time.time()

# Check for existing lease codes in APPEND mode
existing_lease_codes = set()
if append_mode == "APPEND":
    arcpy.AddMessage("Checking for existing lease codes...")
    # Check if Lease_Code field exists
    field_names = [f.name for f in arcpy.ListFields(output_fc)]
    if 'Lease_Code' in field_names:
        with arcpy.da.SearchCursor(output_fc, ['Lease_Code']) as search_cur:
            for row in search_cur:
                if row[0]:
                    existing_lease_codes.add(row[0])
        arcpy.AddMessage(f"Found {len(existing_lease_codes)} existing leases.")
    else:
        arcpy.AddWarning("Lease_Code field not found in output feature class")

prepared_rows = []
needed_areas = set()

# Track seen rows to detect exact duplicates
seen_rows = set()
duplicate_count = 0

with open(csv_path, 'r') as f:
    reader = csv.DictReader(f)
    for raw_row in reader:
        stats['total'] += 1
        
        # Create a hash of the row to detect exact duplicates
        # Use a tuple of all field values (sorted by key for consistency)
        row_tuple = tuple(sorted((k, str(v).strip() if v else '') for k, v in raw_row.items()))
        row_hash = hash(row_tuple)
        
        if row_hash in seen_rows:
            duplicate_count += 1
            stats['skipped'] += 1
            continue
        
        seen_rows.add(row_hash)
        
        section = raw_row.get('Tract_Section', '').strip()
        state = raw_row.get('Lease_State', '').strip()
        township = raw_row.get('Tract_Township', '').strip()
        range_val = raw_row.get('Tract_Range', '').strip()
        qtr_calls = raw_row.get('Tract_QtrCall', '').strip()
        tract_code = raw_row.get('Tract_Code', '').strip()
        lease_code = raw_row.get('Lease_Code', '').strip()
        
        if not section or not state:
            stats['skipped'] += 1
            continue
        
        if append_mode == "APPEND" and lease_code in existing_lease_codes:
            stats['skipped'] += 1
            continue
        
        if state not in MERIDIAN_MAP:
            stats['skipped'] += 1
            continue
        
        twp_num = ''.join(filter(str.isdigit, township))
        twp_dir = 'N' if 'N' in township else 'S'
        rng_num = ''.join(filter(str.isdigit, range_val))
        rng_dir = 'E' if 'E' in range_val else 'W'
        
        if not twp_num or not rng_num or not twp_dir or not rng_dir:
            stats['skipped'] += 1
            continue
        
        state_abbr, meridian = MERIDIAN_MAP[state]
        plssid, _ = build_plss_ids(state_abbr, meridian, twp_num, twp_dir,
                                  rng_num, rng_dir, section, '')
                
        # Check for errors in Tract_QtrCall (empty, ALL, LEGAL, or other unexpected values)
        qtr_calls_upper = qtr_calls.upper() if qtr_calls else ''
        has_error = False
        error_message = ''
        
        if not qtr_calls or not qtr_calls.strip():
            has_error = True
            error_message = "Tract_QtrCall is empty"
        elif qtr_calls_upper in ['ALL', 'LEGAL']:
            has_error = True
            error_message = f"Tract_QtrCall contains '{qtr_calls}' (using whole section)"
        else:
            # Try to parse aliquots
            aliquot_parts_raw = [q.strip() for q in qtr_calls.split('|') if q.strip()]
            aliquot_parts = []
            for aliquot_str in aliquot_parts_raw:
                # Convert to QQ codes for matching against QQ layer
                qq_codes = convert_plss_to_qq(aliquot_str)
                if qq_codes:
                    # Add each QQ code as a separate part to match
                    for qq_code in qq_codes:
                        is_lot = qq_code.startswith('L')
                        aliquot_parts.append({
                            'type': 'lot' if is_lot else 'aliquot',
                            'label': qq_code,
                            'raw': aliquot_str,
                            'qq_code': qq_code
                        })
                else:
                    # Fallback to original parsing if conversion fails
                    aliquot_type, aliquot_label, is_lot = parse_aliquot(aliquot_str)
                    if aliquot_label:  # Only add if parsing succeeded
                        aliquot_parts.append({
                            'type': 'lot' if is_lot else 'aliquot',
                            'label': aliquot_label,
                            'raw': aliquot_str
                        })
                    else:
                        # If parsing also failed, mark as error
                        has_error = True
                        error_message = f"Could not parse Tract_QtrCall: '{qtr_calls}'"
                        break
            
            # If no valid aliquot parts were found, mark as error
            if not has_error and not aliquot_parts:
                has_error = True
                error_message = f"No valid aliquots found in Tract_QtrCall: '{qtr_calls}'"
        
        # If error, use whole section
        if has_error:
            aliquot_parts = [{
                'type': 'aliquot',
                'label': '',
                'raw': 'SECTION',
                'error': True,
                'error_message': error_message
            }]
        elif not aliquot_parts:
            # Fallback to section if still no parts
            aliquot_parts = [{
                'type': 'aliquot',
                'label': '',
                'raw': 'SECTION'
            }]
        
        section_codes = build_section_code_variants(section)
        
        prepared_rows.append({
            'row': raw_row,
            'tract_code': tract_code,
            'lease_code': lease_code,
            'section': section,
            'section_codes': section_codes,
            'state': state,
            'township': township,
            'range': range_val,
            'state_abbr': state_abbr,
            'meridian': meridian,
            'twp_num': twp_num,
            'twp_dir': twp_dir,
            'rng_num': rng_num,
            'rng_dir': rng_dir,
            'aliquot_parts': aliquot_parts,
            'plssid': plssid,
            'qtr_calls': qtr_calls,
            'has_error': has_error,
            'error_message': error_message if has_error else None
        })
        needed_areas.add((state_abbr, meridian, twp_num, twp_dir, rng_num, rng_dir))

if duplicate_count > 0:
    arcpy.AddMessage(f"Removed {duplicate_count} exact duplicate row(s) from input data.")

if not prepared_rows:
    arcpy.AddWarning("No rows remained after pre-filtering input data.")
else:
    # Group prepared rows by state first
    rows_by_state = defaultdict(list)
    needed_areas_by_state = defaultdict(set)
    for prepared in prepared_rows:
        state = prepared['state']
        rows_by_state[state].append(prepared)
        needed_areas_by_state[state].add((
            prepared['state_abbr'],
            prepared['meridian'],
            prepared['twp_num'],
            prepared['twp_dir'],
            prepared['rng_num'],
            prepared['rng_dir']
        ))
    
    arcpy.AddMessage(f"\nProcessing records by state: {', '.join(sorted(rows_by_state.keys()))}")
    
    # Build field list for InsertCursor: SHAPE@, all CSV columns, then custom fields
    # Only include fields that actually exist in the feature class
    existing_field_names = [f.name for f in arcpy.ListFields(output_fc)]
    cursor_fields = ['SHAPE@']  # Always include geometry
    # Add all CSV columns that exist in feature class
    for col in csv_columns:
        if col and col in existing_field_names and col not in cursor_fields:
            cursor_fields.append(col)
    # Add custom fields that exist
    custom_field_names = ['Section', 'Township', 'Range', 'State', 'Match_Method', 
                          'Match_Quality', 'Process_Date', 'Debug_Info']
    for field_name in custom_field_names:
        if field_name in existing_field_names and field_name not in cursor_fields:
            cursor_fields.append(field_name)
    
    arcpy.AddMessage(f"Using {len(cursor_fields)} fields in output: {', '.join(cursor_fields[:10])}...")
    
    # Track unmatched Wyoming records for meridian 34 fallback
    unmatched_wyoming_records = []
    # Track unmatched Colorado records for meridian 23 and 31 fallback
    unmatched_colorado_records = []
    
    processed_count = 0
    with arcpy.da.InsertCursor(output_fc, cursor_fields) as cursor:
        # Process each state separately with its appropriate PLSS layer
        for state, state_rows in rows_by_state.items():
            if state not in PLSS_LAYERS:
                arcpy.AddWarning(f"No PLSS layer configured for state: {state}. Skipping {len(state_rows)} records.")
                continue
            
            plss_layer = PLSS_LAYERS[state]
            arcpy.AddMessage(f"\n{'=' * 80}")
            arcpy.AddMessage(f"Processing {len(state_rows)} {state} records using PLSS layer: {plss_layer}")
            
            # Create PLSS subset for this state
            state_needed_areas = needed_areas_by_state[state]
            plss_subset = create_plss_subset(plss_layer, state_needed_areas)
            if not plss_subset:
                arcpy.AddWarning(f"Could not create PLSS subset for {state}. Skipping {len(state_rows)} records.")
                continue
            
            plss_lookup, section_geoms = build_plss_index(plss_subset)
            
            # Group prepared rows by (Lease_Code, Township, Range, Section)
            # This ensures we combine QQ codes within the same section but keep different sections separate
            grouped_rows = defaultdict(list)
            for prepared in state_rows:
                group_key = (
                    prepared['lease_code'],
                    prepared['township'],
                    prepared['range'],
                    prepared['section']
                )
                grouped_rows[group_key].append(prepared)
            
            # Process all groups for this state
            for group_key, group_rows in grouped_rows.items():
                lease_code, township, range_val, section = group_key
                processed_count += 1
                
                elapsed = time.time() - start_time
                avg_time = elapsed / max(processed_count, 1)
                arcpy.AddMessage(f"\n[{processed_count}] Processing Lease {lease_code} - Sec {section}, T{township}, R{range_val} ({len(group_rows)} tract(s), {elapsed:.1f}s elapsed)")
                
                try:
                    # Collect all geometries and metadata for this group
                    all_geometries = []
                    all_matched_labels = []
                    match_attempts = []
                    match_methods = []
                    all_tract_codes = []
                    all_qtr_calls = []
                    error_messages = []
                    representative_row = group_rows[0]['row']  # Use first row for metadata
                    
                    for prepared in group_rows:
                        all_tract_codes.append(prepared['tract_code'])
                        all_qtr_calls.append(prepared['qtr_calls'])
                        
                        # If there's an error, use whole section geometry
                        if prepared.get('has_error', False):
                            error_messages.append(prepared.get('error_message', 'Unknown error'))
                            # Get section geometry
                            section_key = (prepared['plssid'], prepared['section_codes'][0] if prepared['section_codes'] else None)
                            section_geom = section_geoms.get(section_key)
                            if section_geom:
                                all_geometries.append(section_geom)
                                all_matched_labels.append(f"Section {section} (error: {prepared.get('error_message', 'Unknown')})")
                                match_methods.append("Section Fallback (Error)")
                        else:
                            # Process aliquots normally
                            for part in prepared['aliquot_parts']:
                                geometries, labels, method = try_match_aliquot(
                                    plss_lookup,
                                    section_geoms,
                                    prepared['plssid'],
                                    prepared['section_codes'],
                                    part['type'],
                                    part['label'],
                                    match_attempts
                                )
                                
                                if geometries:
                                    all_geometries.extend(geometries)
                                    all_matched_labels.extend(labels)
                                    if method not in match_methods:
                                        match_methods.append(method)
                    
                    if all_geometries:
                        # Combine all geometries for this group (same section)
                        if len(all_geometries) == 1:
                            final_geom = all_geometries[0]
                        else:
                            final_geom = all_geometries[0]
                            for geom in all_geometries[1:]:
                                final_geom = final_geom.union(geom)
                        
                        # Determine match quality
                        if error_messages:
                            match_quality = "Section (Error)"
                            stats['section_fallback'] += 1
                        elif match_methods and all(m.startswith("Exact") for m in match_methods):
                            match_quality = "Exact"
                            stats['exact_match'] += 1
                        elif any("Parent" in m for m in match_methods):
                            match_quality = "Parent"
                            stats['parent_match'] += 1
                        elif any("Section" in m for m in match_methods):
                            match_quality = "Section"
                            stats['section_fallback'] += 1
                        else:
                            match_quality = "Mixed"
                        
                        match_quality_counts[match_quality] = match_quality_counts.get(match_quality, 0) + 1
                        
                        # Build debug info
                        debug_parts = []
                        if error_messages:
                            debug_parts.append(f"Errors: {', '.join(set(error_messages))}")
                        if match_methods:
                            debug_parts.append(f"Methods: {', '.join(set(match_methods))}")
                        debug_parts.append(f"Attempts: {len(match_attempts)}")
                        debug_info = "; ".join(debug_parts)
                        
                        # Combine tract codes and qtr calls for display
                        tract_codes_str = ", ".join(set(all_tract_codes))
                        qtr_calls_str = " | ".join(set([qc for qc in all_qtr_calls if qc]))
                        
                        arcpy.AddMessage(f"   ✓ MATCHED - Quality: {match_quality}, Geometries: {len(all_geometries)}, Tracts: {len(set(all_tract_codes))}")
                        if error_messages:
                            arcpy.AddMessage(f"   ⚠ Errors: {', '.join(set(error_messages))}")
                        
                        # Build row data to match cursor_fields exactly
                        row_data = []
                        for field_name in cursor_fields:
                            if field_name == 'SHAPE@':
                                row_data.append(final_geom)
                            elif field_name in csv_columns:
                                # For combined fields, use combined values
                                if field_name == 'Tract_Code':
                                    row_data.append(tract_codes_str)
                                elif field_name == 'Tract_QtrCall':
                                    row_data.append(qtr_calls_str)
                                else:
                                    row_data.append(representative_row.get(field_name, ''))
                            elif field_name == 'Section':
                                row_data.append(section)
                            elif field_name == 'Township':
                                row_data.append(township)
                            elif field_name == 'Range':
                                row_data.append(range_val)
                            elif field_name == 'State':
                                row_data.append(group_rows[0]['state'])
                            elif field_name == 'Match_Method':
                                row_data.append(f"Matched: {', '.join(list(set(all_matched_labels))[:3])}..." if all_matched_labels else "Section")
                            elif field_name == 'Match_Quality':
                                row_data.append(match_quality)
                            elif field_name == 'Process_Date':
                                row_data.append(process_date)
                            elif field_name == 'Debug_Info':
                                row_data.append(debug_info)
                            else:
                                # Unknown field, use empty string
                                row_data.append('')
                        
                        cursor.insertRow(row_data)
                    else:
                        stats['no_match'] += 1
                        arcpy.AddMessage(f"   ✗ NO MATCH - Keys attempted: {len(match_attempts)}")
                        if len(failed_matches) < 10:
                            failed_matches.append({
                                'lease': lease_code,
                                'section': section,
                                'township': township,
                                'range': range_val,
                                'tracts': list(set(all_tract_codes)),
                                'attempts': len(match_attempts)
                            })
                        
                        # Store Wyoming records for meridian 34 fallback
                        if group_rows[0]['state'] == 'WYOMING':
                            unmatched_wyoming_records.append({
                                'group_key': group_key,
                                'group_rows': group_rows,
                                'representative_row': representative_row,
                                'all_tract_codes': all_tract_codes,
                                'all_qtr_calls': all_qtr_calls
                            })
                        # Store Colorado records for meridian 23/31 fallback
                        elif group_rows[0]['state'] == 'COLORADO':
                            unmatched_colorado_records.append({
                                'group_key': group_key,
                                'group_rows': group_rows,
                                'representative_row': representative_row,
                                'all_tract_codes': all_tract_codes,
                                'all_qtr_calls': all_qtr_calls
                            })
                        
                except Exception as e:
                    arcpy.AddError(f"Error processing lease {lease_code}, section {section}: {str(e)}")
                    import traceback
                    arcpy.AddError(traceback.format_exc())
                    stats['errors'] += 1

    # Retry unmatched Wyoming records with meridian 34
    if unmatched_wyoming_records:
        arcpy.AddMessage(f"\n{'=' * 80}")
        arcpy.AddMessage(f"Retrying {len(unmatched_wyoming_records)} unmatched Wyoming records with meridian 34...")
        
        # Rebuild prepared rows with meridian 34
        wy34_prepared_rows = []
        wy34_needed_areas = set()
        
        for unmatched in unmatched_wyoming_records:
            group_rows = unmatched['group_rows']
            for prepared in group_rows:
                # Rebuild PLSSID with meridian 34
                plssid_34, _ = build_plss_ids(
                    'WY', '34',  # Use meridian 34
                    prepared['twp_num'],
                    prepared['twp_dir'],
                    prepared['rng_num'],
                    prepared['rng_dir'],
                    prepared['section'],
                    ''
                )
                
                # Create new prepared row with meridian 34 PLSSID
                wy34_prepared = prepared.copy()
                wy34_prepared['plssid'] = plssid_34
                wy34_prepared['meridian'] = '34'
                wy34_prepared_rows.append(wy34_prepared)
                wy34_needed_areas.add(('WY', '34', prepared['twp_num'], prepared['twp_dir'], 
                                      prepared['rng_num'], prepared['rng_dir']))
        
        if wy34_prepared_rows:
            # Create PLSS subset for meridian 34
            wy34_plss_subset = create_plss_subset(plss_layer, wy34_needed_areas)
            if wy34_plss_subset:
                wy34_plss_lookup, wy34_section_geoms = build_plss_index(wy34_plss_subset)
                
                # Group by same key structure
                wy34_grouped_rows = defaultdict(list)
                for prepared in wy34_prepared_rows:
                    group_key = (
                        prepared['lease_code'],
                        prepared['township'],
                        prepared['range'],
                        prepared['section']
                    )
                    wy34_grouped_rows[group_key].append(prepared)
                
                # Retry matching with meridian 34
                wy34_matched_count = 0
                with arcpy.da.InsertCursor(output_fc, cursor_fields) as cursor:
                    for group_key, group_rows in wy34_grouped_rows.items():
                        lease_code, township, range_val, section = group_key
                        
                        try:
                            # Collect all geometries and metadata for this group
                            all_geometries = []
                            all_matched_labels = []
                            match_attempts = []
                            match_methods = []
                            all_tract_codes = []
                            all_qtr_calls = []
                            error_messages = []
                            representative_row = group_rows[0]['row']
                            
                            for prepared in group_rows:
                                all_tract_codes.append(prepared['tract_code'])
                                all_qtr_calls.append(prepared['qtr_calls'])
                                
                                # If there's an error, use whole section geometry
                                if prepared.get('has_error', False):
                                    error_messages.append(prepared.get('error_message', 'Unknown error'))
                                    section_key = (prepared['plssid'], prepared['section_codes'][0] if prepared['section_codes'] else None)
                                    section_geom = wy34_section_geoms.get(section_key)
                                    if section_geom:
                                        all_geometries.append(section_geom)
                                        all_matched_labels.append(f"Section {section} (error: {prepared.get('error_message', 'Unknown')})")
                                        match_methods.append("Section Fallback (Error)")
                                else:
                                    # Process aliquots normally
                                    for part in prepared['aliquot_parts']:
                                        geometries, labels, method = try_match_aliquot(
                                            wy34_plss_lookup,
                                            wy34_section_geoms,
                                            prepared['plssid'],
                                            prepared['section_codes'],
                                            part['type'],
                                            part['label'],
                                            match_attempts
                                        )
                                        
                                        if geometries:
                                            all_geometries.extend(geometries)
                                            all_matched_labels.extend(labels)
                                            if method not in match_methods:
                                                match_methods.append(method)
                            
                            if all_geometries:
                                # Combine all geometries for this group
                                if len(all_geometries) == 1:
                                    final_geom = all_geometries[0]
                                else:
                                    final_geom = all_geometries[0]
                                    for geom in all_geometries[1:]:
                                        final_geom = final_geom.union(geom)
                                
                                # Determine match quality
                                if error_messages:
                                    match_quality = "Section (Error)"
                                    stats['section_fallback'] += 1
                                elif match_methods and all(m.startswith("Exact") for m in match_methods):
                                    match_quality = "Exact"
                                    stats['exact_match'] += 1
                                elif any("Parent" in m for m in match_methods):
                                    match_quality = "Parent"
                                    stats['parent_match'] += 1
                                elif any("Section" in m for m in match_methods):
                                    match_quality = "Section"
                                    stats['section_fallback'] += 1
                                else:
                                    match_quality = "Mixed"
                                
                                match_quality_counts[match_quality] = match_quality_counts.get(match_quality, 0) + 1
                                
                                # Build debug info
                                debug_parts = []
                                if error_messages:
                                    debug_parts.append(f"Errors: {', '.join(set(error_messages))}")
                                if match_methods:
                                    debug_parts.append(f"Methods: {', '.join(set(match_methods))}")
                                debug_parts.append(f"Attempts: {len(match_attempts)}")
                                debug_parts.append("Meridian 34 fallback")
                                debug_info = "; ".join(debug_parts)
                                
                                # Combine tract codes and qtr calls for display
                                tract_codes_str = ", ".join(set(all_tract_codes))
                                qtr_calls_str = " | ".join(set([qc for qc in all_qtr_calls if qc]))
                                
                                arcpy.AddMessage(f"   ✓ MATCHED (WY34) - Quality: {match_quality}, Geometries: {len(all_geometries)}")
                                
                                # Build row data to match cursor_fields exactly
                                row_data = []
                                for field_name in cursor_fields:
                                    if field_name == 'SHAPE@':
                                        row_data.append(final_geom)
                                    elif field_name in csv_columns:
                                        if field_name == 'Tract_Code':
                                            row_data.append(tract_codes_str)
                                        elif field_name == 'Tract_QtrCall':
                                            row_data.append(qtr_calls_str)
                                        else:
                                            row_data.append(representative_row.get(field_name, ''))
                                    elif field_name == 'Section':
                                        row_data.append(section)
                                    elif field_name == 'Township':
                                        row_data.append(township)
                                    elif field_name == 'Range':
                                        row_data.append(range_val)
                                    elif field_name == 'State':
                                        row_data.append(group_rows[0]['state'])
                                    elif field_name == 'Match_Method':
                                        row_data.append(f"Matched (WY34): {', '.join(list(set(all_matched_labels))[:3])}..." if all_matched_labels else "Section")
                                    elif field_name == 'Match_Quality':
                                        row_data.append(match_quality)
                                    elif field_name == 'Process_Date':
                                        row_data.append(process_date)
                                    elif field_name == 'Debug_Info':
                                        row_data.append(debug_info)
                                    else:
                                        row_data.append('')
                                
                                cursor.insertRow(row_data)
                                wy34_matched_count += 1
                                stats['no_match'] -= 1  # Remove from no_match count since we matched
                                
                        except Exception as e:
                            arcpy.AddWarning(f"Error processing WY34 retry for lease {lease_code}, section {section}: {str(e)}")
                
                arcpy.AddMessage(f"Matched {wy34_matched_count} additional records using meridian 34 fallback.")
    
    # Retry unmatched Colorado records with meridians 23 and 31
    if unmatched_colorado_records:
        arcpy.AddMessage(f"\n{'=' * 80}")
        arcpy.AddMessage(f"Retrying {len(unmatched_colorado_records)} unmatched Colorado records with meridians 23 and 31...")
        
        # Try meridian 23 first (most common after 06)
        co_meridians = ['23', '31']  # Try 23 first, then 31
        
        for co_meridian in co_meridians:
            if not unmatched_colorado_records:
                break  # All records matched, no need to try next meridian
            
            arcpy.AddMessage(f"\nTrying Colorado meridian {co_meridian}...")
            
            # Rebuild prepared rows with current meridian
            co_prepared_rows = []
            co_needed_areas = set()
            
            for unmatched in unmatched_colorado_records:
                group_rows = unmatched['group_rows']
                for prepared in group_rows:
                    # Rebuild PLSSID with current meridian
                    plssid_co, _ = build_plss_ids(
                        'CO', co_meridian,
                        prepared['twp_num'],
                        prepared['twp_dir'],
                        prepared['rng_num'],
                        prepared['rng_dir'],
                        prepared['section'],
                        ''
                    )
                    
                    # Create new prepared row with new meridian PLSSID
                    co_prepared = prepared.copy()
                    co_prepared['plssid'] = plssid_co
                    co_prepared['meridian'] = co_meridian
                    co_prepared_rows.append(co_prepared)
                    co_needed_areas.add(('CO', co_meridian, prepared['twp_num'], prepared['twp_dir'], 
                                        prepared['rng_num'], prepared['rng_dir']))
            
            if co_prepared_rows:
                # Create PLSS subset for this meridian
                co_plss_layer = PLSS_LAYERS['COLORADO']
                co_plss_subset = create_plss_subset(co_plss_layer, co_needed_areas)
                if co_plss_subset:
                    co_plss_lookup, co_section_geoms = build_plss_index(co_plss_subset)
                    
                    # Group by same key structure
                    co_grouped_rows = defaultdict(list)
                    for prepared in co_prepared_rows:
                        group_key = (
                            prepared['lease_code'],
                            prepared['township'],
                            prepared['range'],
                            prepared['section']
                        )
                        co_grouped_rows[group_key].append(prepared)
                    
                    # Retry matching with this meridian
                    co_matched_count = 0
                    co_still_unmatched = []
                    
                    with arcpy.da.InsertCursor(output_fc, cursor_fields) as cursor:
                        for group_key, group_rows in co_grouped_rows.items():
                            lease_code, township, range_val, section = group_key
                            
                            try:
                                # Collect all geometries and metadata for this group
                                all_geometries = []
                                all_matched_labels = []
                                match_attempts = []
                                match_methods = []
                                all_tract_codes = []
                                all_qtr_calls = []
                                error_messages = []
                                representative_row = group_rows[0]['row']
                                
                                for prepared in group_rows:
                                    all_tract_codes.append(prepared['tract_code'])
                                    all_qtr_calls.append(prepared['qtr_calls'])
                                    
                                    # If there's an error, use whole section geometry
                                    if prepared.get('has_error', False):
                                        error_messages.append(prepared.get('error_message', 'Unknown error'))
                                        section_key = (prepared['plssid'], prepared['section_codes'][0] if prepared['section_codes'] else None)
                                        section_geom = co_section_geoms.get(section_key)
                                        if section_geom:
                                            all_geometries.append(section_geom)
                                            all_matched_labels.append(f"Section {section} (error: {prepared.get('error_message', 'Unknown')})")
                                            match_methods.append("Section Fallback (Error)")
                                    else:
                                        # Process aliquots normally
                                        for part in prepared['aliquot_parts']:
                                            geometries, labels, method = try_match_aliquot(
                                                co_plss_lookup,
                                                co_section_geoms,
                                                prepared['plssid'],
                                                prepared['section_codes'],
                                                part['type'],
                                                part['label'],
                                                match_attempts
                                            )
                                            
                                            if geometries:
                                                all_geometries.extend(geometries)
                                                all_matched_labels.extend(labels)
                                                if method not in match_methods:
                                                    match_methods.append(method)
                                
                                if all_geometries:
                                    # Combine all geometries for this group
                                    if len(all_geometries) == 1:
                                        final_geom = all_geometries[0]
                                    else:
                                        final_geom = all_geometries[0]
                                        for geom in all_geometries[1:]:
                                            final_geom = final_geom.union(geom)
                                    
                                    # Determine match quality
                                    if error_messages:
                                        match_quality = "Section (Error)"
                                        stats['section_fallback'] += 1
                                    elif match_methods and all(m.startswith("Exact") for m in match_methods):
                                        match_quality = "Exact"
                                        stats['exact_match'] += 1
                                    elif any("Parent" in m for m in match_methods):
                                        match_quality = "Parent"
                                        stats['parent_match'] += 1
                                    elif any("Section" in m for m in match_methods):
                                        match_quality = "Section"
                                        stats['section_fallback'] += 1
                                    else:
                                        match_quality = "Mixed"
                                    
                                    match_quality_counts[match_quality] = match_quality_counts.get(match_quality, 0) + 1
                                    
                                    # Build debug info
                                    debug_parts = []
                                    if error_messages:
                                        debug_parts.append(f"Errors: {', '.join(set(error_messages))}")
                                    if match_methods:
                                        debug_parts.append(f"Methods: {', '.join(set(match_methods))}")
                                    debug_parts.append(f"Attempts: {len(match_attempts)}")
                                    debug_parts.append(f"Meridian {co_meridian} fallback")
                                    debug_info = "; ".join(debug_parts)
                                    
                                    # Combine tract codes and qtr calls for display
                                    tract_codes_str = ", ".join(set(all_tract_codes))
                                    qtr_calls_str = " | ".join(set([qc for qc in all_qtr_calls if qc]))
                                    
                                    arcpy.AddMessage(f"   ✓ MATCHED (CO{co_meridian}) - Quality: {match_quality}, Geometries: {len(all_geometries)}")
                                    
                                    # Build row data to match cursor_fields exactly
                                    row_data = []
                                    for field_name in cursor_fields:
                                        if field_name == 'SHAPE@':
                                            row_data.append(final_geom)
                                        elif field_name in csv_columns:
                                            if field_name == 'Tract_Code':
                                                row_data.append(tract_codes_str)
                                            elif field_name == 'Tract_QtrCall':
                                                row_data.append(qtr_calls_str)
                                            else:
                                                row_data.append(representative_row.get(field_name, ''))
                                        elif field_name == 'Section':
                                            row_data.append(section)
                                        elif field_name == 'Township':
                                            row_data.append(township)
                                        elif field_name == 'Range':
                                            row_data.append(range_val)
                                        elif field_name == 'State':
                                            row_data.append(group_rows[0]['state'])
                                        elif field_name == 'Match_Method':
                                            row_data.append(f"Matched (CO{co_meridian}): {', '.join(list(set(all_matched_labels))[:3])}..." if all_matched_labels else "Section")
                                        elif field_name == 'Match_Quality':
                                            row_data.append(match_quality)
                                        elif field_name == 'Process_Date':
                                            row_data.append(process_date)
                                        elif field_name == 'Debug_Info':
                                            row_data.append(debug_info)
                                        else:
                                            row_data.append('')
                                    
                                    cursor.insertRow(row_data)
                                    co_matched_count += 1
                                    stats['no_match'] -= 1  # Remove from no_match count since we matched
                                else:
                                    # Still no match, keep for next meridian attempt
                                    co_still_unmatched.append({
                                        'group_key': group_key,
                                        'group_rows': group_rows,
                                        'representative_row': representative_row,
                                        'all_tract_codes': all_tract_codes,
                                        'all_qtr_calls': all_qtr_calls
                                    })
                                    
                            except Exception as e:
                                arcpy.AddWarning(f"Error processing CO{co_meridian} retry for lease {lease_code}, section {section}: {str(e)}")
                    
                    arcpy.AddMessage(f"Matched {co_matched_count} additional records using Colorado meridian {co_meridian} fallback.")
                    
                    # Update unmatched list for next meridian attempt
                    unmatched_colorado_records = co_still_unmatched


arcpy.AddMessage(f"\n{'=' * 80}")
arcpy.AddMessage(f"Total rows: {stats['total']}")
arcpy.AddMessage(f"Skipped: {stats['skipped']}")
arcpy.AddMessage(f"Exact matches: {stats['exact_match']}")
arcpy.AddMessage(f"Parent matches: {stats['parent_match']}")
arcpy.AddMessage(f"Section fallbacks: {stats['section_fallback']}")
arcpy.AddMessage(f"No matches: {stats['no_match']}")
arcpy.AddMessage(f"Errors: {stats['errors']}")
total_matched = stats['exact_match'] + stats['parent_match'] + stats['section_fallback']
arcpy.AddMessage(f"Total matched: {total_matched}")
arcpy.AddMessage(f"Success rate: {total_matched/max(stats['total']-stats['skipped'], 1)*100:.1f}%")

if match_quality_counts:
    arcpy.AddMessage(f"\nMatch Quality Distribution:")
    for quality, count in sorted(match_quality_counts.items()):
        arcpy.AddMessage(f"  {quality}: {count}")

if failed_matches:
    arcpy.AddMessage(f"\n{'=' * 80}")
    arcpy.AddMessage(f"=== FIRST {len(failed_matches)} FAILED MATCHES ===")
    for i, fail in enumerate(failed_matches, 1):
        arcpy.AddMessage(f"\n{i}. Lease: {fail['lease']}")
        arcpy.AddMessage(f"   Sec {fail['section']}, T{fail['township']}, R{fail['range']}")
        arcpy.AddMessage(f"   Tracts: {fail['tracts']}")
        arcpy.AddMessage(f"   Queries attempted: {fail['attempts']}")