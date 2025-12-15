import arcpy
import csv
import os
import datetime
import re
from collections import defaultdict

# Define PLSS layer URLs by state
PLSS_LAYERS = {
    'WYOMING': "https://services.wygisc.org/hostgis/rest/services/GeoHub/BLMPLSSQuarterQuarterSections/MapServer/0",
    'COLORADO': "https://gis.blm.gov/coarcgis/rest/services/cadastral/BLM_CO_PLSS/MapServer/3"
}

MERIDIAN_MAP = {
    'WYOMING': ('WY', '06'),
    'COLORADO': ('CO', '06'),  # Primary meridian, with fallbacks to 23 and 31
}

# State name to abbreviation mapping
STATE_ABBREVIATIONS = {
    'WYOMING': 'WY',
    'COLORADO': 'CO'
}

# Constants for PLSS validation and operations
PLSS_QUERY_BATCH_SIZE = 10  # Number of PLSSID prefixes to process at a time
PROGRESS_REPORT_INTERVAL_FEATURES = 500  # Report progress every N features
PROGRESS_REPORT_INTERVAL_BATCHES = 10  # Report progress every N batches
ESRI_GEOMETRY_INTERSECTION = 4  # ArcGIS geometry intersection operation code
EXCLUDED_FIELD_TYPES = ['OID', 'Geometry']  # Field types to exclude when copying schema

# Match quality constants
MATCH_QUALITY_ALL = "Created From Section, QtrCall is 'ALL'"
MATCH_QUALITY_LEGAL_OR_EMPTY = "Created From Section, QtrCall is 'LEGAL' or Empty"
MATCH_QUALITY_EXACT = "Created From Quarter Call Exactly"
MATCH_QUALITY_PARENT = "Parent"
MATCH_QUALITY_SECTION_MISMATCH = "Section (Data Mismatch)"
MATCH_QUALITY_MIXED = "Mixed"
MATCH_QUALITY_FROM_LEASE_DESC = "Created From Lease Legal Description"

def parse_aliquot(aliquot_str): # Redundant function, script primarily uses convert_qq_to_plss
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

def convert_qq_to_plss(plss_string):
    """
    Convert Excalibur aliquot description to quarter-quarter section codes.

    Examples:
        "E/2SW/4" -> (["NESW", "SESW"], {})
        "SE/4" -> (["NWSE", "NESE", "SWSE", "SESE"], {})  # All children of SE/4
        "SW/4SE/4" -> (["SWSE"], {})  # SW quarter of SE quarter
        "SE/4SW/4" -> (["SESW"], {})  # SE quarter of SW quarter
        "W/2" -> (["NWNW", "NENW", "SWNW", "SENW", "NWSW", "NESW", "SWSW", "SESW"], {})  # All children of NW/4 and SW/4
        "LOT3" -> (["L3"], {})
        "N/2" -> (["NWNW", "NENW", "SWNW", "SENW", "NWNE", "NENE", "SWNE", "SENE"], {})
        "S/2N/2SE/4" -> (["NWSE", "NESE"], {"NWSE": ["S/2"], "NESE": ["S/2"]})  # Sub-QQ subdivision

    Returns:
        tuple: (qq_codes, subdivision_dict) where:
            - qq_codes: list of QQ code strings
            - subdivision_dict: dict mapping QQ codes to list of subdivision directions (empty if none)
    """
    if not plss_string or not plss_string.strip():
        return ([], {})
    
    segments = [s.strip() for s in plss_string.split("|") if s.strip()]
    qq_codes = []
    subdivisions = {}  # Track sub-QQ (beyond quarter-quarter) subdivisions for geometry clipping

    base_map = {
        "NW/4": ["NWNW", "NENW", "SWNW", "SENW"],
        "NE/4": ["NWNE", "NENE", "SWNE", "SENE"],
        "SW/4": ["NWSW", "NESW", "SWSW", "SESW"],
        "SE/4": ["NWSE", "NESE", "SWSE", "SESE"]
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
            # PLSS notation is read right-to-left, so reverse the fractions
            # e.g., "S/2N/2" means: start with N/2 (north half), then take S/2 (south half of that)
            reversed_fractions = list(reversed(fractions))

            # Start with all quarters
            active_quarters = ["NW/4", "NE/4", "SW/4", "SE/4"]

            # Apply first fraction (last in original order) to determine which quarters
            if reversed_fractions[0] == "N/2":
                active_quarters = ["NW/4", "NE/4"]
            elif reversed_fractions[0] == "S/2":
                active_quarters = ["SW/4", "SE/4"]
            elif reversed_fractions[0] == "E/2":
                active_quarters = ["NE/4", "SE/4"]
            elif reversed_fractions[0] == "W/2":
                active_quarters = ["NW/4", "SW/4"]

            # Get QQ codes for active quarters
            all_qq = []
            for q in active_quarters:
                if q in base_map:
                    all_qq.extend(base_map[q])

            # Apply remaining fractions to the QQ codes within each quarter
            # Each quarter contributes 4 QQ codes, so we process in groups of 4
            if len(reversed_fractions) > 1:
                result_qq = []
                num_quarters = len(active_quarters)
                for q_idx in range(num_quarters):
                    quarter_qq = all_qq[q_idx*4:(q_idx+1)*4]  # 4 QQ codes for this quarter
                    current_set = quarter_qq
                    remaining_subdivisions = []  # Track sub-QQ subdivisions for this path

                    # Apply remaining fractions (already reversed)
                    for fraction in reversed_fractions[1:]:
                        if len(current_set) == 1:
                            # Already at single QQ, this is a sub-QQ subdivision
                            remaining_subdivisions.append(fraction)
                            continue
                        elif len(current_set) == 2:
                            # Two QQ codes - some operations reduce to 1, others become sub-QQ
                            if fraction in ["N/2", "S/2"]:
                                # Can't apply N/2 or S/2 to 2 horizontal QQs at QQ level
                                remaining_subdivisions.append(fraction)
                                continue

                        if fraction == "N/2":
                            # North half: first 2 positions [0,1]
                            if len(current_set) >= 2:
                                current_set = current_set[:2]
                        elif fraction == "S/2":
                            # South half: last 2 positions [2,3]
                            if len(current_set) >= 4:
                                current_set = current_set[2:]
                        elif fraction == "E/2":
                            # East half: positions 1,3 [1,3]
                            if len(current_set) >= 4:
                                current_set = [current_set[1], current_set[3]]
                            elif len(current_set) == 2:
                                current_set = [current_set[1]]
                        elif fraction == "W/2":
                            # West half: positions 0,2 [0,2]
                            if len(current_set) >= 4:
                                current_set = [current_set[0], current_set[2]]
                            elif len(current_set) == 2:
                                current_set = [current_set[0]]

                    result_qq.extend(current_set)

                    # Track subdivisions for the resulting QQs
                    if remaining_subdivisions:
                        for qq in current_set:
                            if qq not in subdivisions:
                                subdivisions[qq] = []
                            subdivisions[qq].extend(remaining_subdivisions)

                qq_codes.extend(result_qq)
            else:
                # Only one fraction, just get all QQ codes for active quarters
                qq_codes.extend(all_qq)
            continue
        
        # Get the parent quarter (last one is the parent in PLSS notation)
        # e.g., "SW/4SE/4" means "SW quarter of SE quarter" SWSE
        # e.g., "SE/4SW/4" means "SE quarter of SW quarter" SESW
        if not quarters:
            continue
        
        parent_quarter = quarters[-1]  # Last quarter is the parent
        if parent_quarter not in base_map:
            continue
        
        qq_list = base_map[parent_quarter].copy()

        # Apply fractions in REVERSE order (PLSS notation is read right-to-left)
        # "S/2N/2SE/4" means: start with SE/4, take N/2, then take S/2 of that
        current_set = qq_list
        remaining_subdivisions = []  # Track subdivisions that go beyond QQ level

        for fraction in reversed(fractions):
            if len(current_set) == 1:
                # We've already reduced to a single QQ - any more fractions are sub-QQ subdivisions
                remaining_subdivisions.append(fraction)
                continue
            elif len(current_set) < 2:
                # If we've reduced too much and it's not exactly 1, break
                break

            if fraction == "N/2":
                # North half: first two (NW and NE positions)
                if len(current_set) >= 2:
                    current_set = [current_set[0], current_set[1]]
            elif fraction == "S/2":
                # South half: last two (SW and SE positions)
                if len(current_set) >= 4:
                    current_set = [current_set[2], current_set[3]]
                elif len(current_set) == 2:
                    # Can't subdivide 2 elements with S/2 at QQ level, this becomes sub-QQ
                    remaining_subdivisions.append(fraction)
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
            # If there are remaining subdivisions, track them for each QQ in current_set
            if remaining_subdivisions:
                for qq in current_set:
                    if qq not in subdivisions:
                        subdivisions[qq] = []
                    subdivisions[qq].extend(remaining_subdivisions)

    # Deduplicate and sort
    qq_codes = sorted(list(set(qq_codes)))

    # Always return a tuple (qq_codes, subdivisions_dict) for consistent interface
    # Even if subdivisions is empty, callers can rely on consistent return type
    return (qq_codes, subdivisions)


# ============================================================================
# Lot Parsing Functions (from Lease_LegalDesc)
# ============================================================================

def parse_lease_legal_desc(legal_desc):
    """
    Parse a Lease_LegalDesc string and return a structured dictionary.

    Args:
        legal_desc: String like "T24N-R86W|SEC 2: SW/4NW/4, LOTS 3-4|SEC 3: S/2N/2, LOTS 1-4"
                    Also handles variations like "T19-R93W" (missing direction letter)

    Returns:
        Dictionary structure:
        {
            'T24N-R86W': {
                '2': {
                    'aliquots': ['SW/4NW/4'],
                    'lots': ['3', '4']
                },
                '3': {
                    'aliquots': ['S/2N/2'],
                    'lots': ['1', '2', '3', '4']
                }
            }
        }

    BUG FIX: Updated regex to handle inconsistent township-range formats where
    direction letters (N/S/E/W) may be missing (e.g., "T19-R93W" instead of "T19N-R93W").
    This was causing some leases to fail legal description parsing, preventing lot
    detection when quarter calls didn't match PLSS layer exactly.
    """
    if not legal_desc or not legal_desc.strip():
        return {}

    result = {}

    # Pattern to find township-range like T24N-R86W or T24-R86W (direction optional)
    # Also handles spaces around dash: T12N - R90W
    twp_rng_pattern = r'T\d+[NS]?\s*-\s*R\d+[EW]?'
    twp_rng_matches = list(re.finditer(twp_rng_pattern, legal_desc))

    if not twp_rng_matches:
        return result

    # Process each township-range group
    for i, match in enumerate(twp_rng_matches):
        twp_rng_raw = match.group()
        # Normalize the key by removing spaces (T12N - R90W -> T12N-R90W)
        twp_rng = twp_rng_raw.replace(' ', '')
        start_pos = match.end()

        # Find the end position (start of next township-range or end of string)
        if i < len(twp_rng_matches) - 1:
            end_pos = twp_rng_matches[i + 1].start()
        else:
            end_pos = len(legal_desc)

        # Extract the section descriptions for this township-range
        twp_rng_content = legal_desc[start_pos:end_pos]

        # Parse sections within this township-range
        sections_dict = parse_sections(twp_rng_content)

        if sections_dict:
            result[twp_rng] = sections_dict

    return result


def parse_sections(content):
    """
    Parse section descriptions from a township-range block.

    Args:
        content: String like "|SEC 2: SW/4NW/4, LOTS 3-4|SEC 3: S/2N/2, LOTS 1-4"

    Returns:
        {
            '2': {'aliquots': ['SW/4NW/4'], 'lots': ['3', '4']},
            '3': {'aliquots': ['S/2N/2'], 'lots': ['1', '2', '3', '4']}
        }
    """
    result = {}

    # Pattern: SEC or SECTION followed by number and colon
    section_pattern = r'(?:SEC(?:TION)?)\s+(\d+)\s*:\s*([^|]+)'

    for match in re.finditer(section_pattern, content, re.IGNORECASE):
        section_num = match.group(1)
        section_content = match.group(2).strip()

        # Parse the section content
        parsed = parse_section_content(section_content)
        result[section_num] = parsed

    return result


def parse_section_content(content):
    """
    Parse the content of a single section to extract aliquots and lots.

    Args:
        content: String like "SW/4NW/4, LOTS 3-4" or "LOT 4 (30.67), W/2SW/4"
                 or "SW/4NW/4, LOTS 3, 4" (where the lot numbers continue after LOTS)

    Returns:
        {'aliquots': ['SW/4NW/4'], 'lots': ['3', '4']}
    """
    result = {
        'aliquots': [],
        'lots': []
    }

    # First, extract ALL lot specifications from the content
    # Pattern matches: LOTS, LOT, or fractional lots like S/2 OF LOT
    # Includes numbers, commas, spaces, hyphens, &, parentheses (for acreage), periods (for decimals), and AND
    # Space after LOTS? is optional to handle cases like "LOT1" or "LOT17-33"
    lot_pattern = r'(?:[NSEW]/\d+\s+OF\s+)?LOTS?\s*[0-9,\s\-&().AND]+'

    lot_matches = list(re.finditer(lot_pattern, content, re.IGNORECASE))

    # Track what we've already processed
    processed_ranges = []

    for match in lot_matches:
        lot_spec = match.group()
        lots = parse_lot_specification(lot_spec)
        result['lots'].extend(lots)
        processed_ranges.append((match.start(), match.end()))

    # Now extract aliquots from the remaining content
    # Build a list of character indices that were part of lot specifications
    lot_indices = set()
    for start, end in processed_ranges:
        lot_indices.update(range(start, end))

    # Extract non-lot content
    remaining_content = []
    for i, char in enumerate(content):
        if i not in lot_indices:
            remaining_content.append(char)

    remaining_str = ''.join(remaining_content)

    # Split remaining content by commas to get aliquots
    parts = remaining_str.split(',')
    for part in parts:
        part = part.strip()

        if not part:
            continue

        # Remove any acreage info like (30.67)
        clean_part = re.sub(r'\([^)]+\)', '', part).strip()
        if clean_part:
            result['aliquots'].append(clean_part)

    return result


def parse_lot_specification(lot_str):
    """
    Parse lot specifications and return list of lot numbers.

    Args:
        lot_str: String like "LOTS 3-4" or "LOT 4 (30.67)" or "LOTS 1, 2, 3"
                 or "S/2 OF LOT 1 (18.79)" or "Lot 1, 2, 3-6, 7, 8"

    Returns:
        List of lot numbers as strings: ['3', '4'] or ['4'] or ['1', '2', '3']
    """
    lots = []

    # Remove any acreage info like (30.67) first
    clean_str = re.sub(r'\([^)]+\)', '', lot_str).strip()

    # Check if this is a fractional description like "S/2 OF LOT 1"
    # If it contains aliquot fractions before LOT, just extract the lot numbers
    if re.search(r'[NSEW]/\d+\s+OF\s+LOT', clean_str, re.IGNORECASE):
        lot_numbers = re.findall(r'LOT\s+(\d+)', clean_str, re.IGNORECASE)
        return lot_numbers

    # Remove "LOTS" or "LOT" prefix to normalize the string
    # Make space optional to handle cases like "LOT1" or "LOT17-33"
    clean_str = re.sub(r'LOTS?\s*', '', clean_str, flags=re.IGNORECASE).strip()

    # Split by common delimiters: commas, "and", "&"
    # First normalize "and" and "&" to commas
    clean_str = re.sub(r'\s+and\s+', ',', clean_str, flags=re.IGNORECASE)
    clean_str = re.sub(r'\s*&\s*', ',', clean_str)

    # Split by commas
    comma_parts = clean_str.split(',')

    for part in comma_parts:
        part = part.strip()

        if not part:
            continue

        # Check for range (e.g., "3-4" or "1-3")
        range_match = re.match(r'(\d+)\s*-\s*(\d+)', part)
        if range_match:
            start = int(range_match.group(1))
            end = int(range_match.group(2))
            for i in range(start, end + 1):
                lots.append(str(i))
        else:
            # Single lot number
            single_match = re.search(r'\d+', part)
            if single_match:
                lots.append(single_match.group())

    return lots


def get_lots_for_tract(legal_desc, section, township, range_val):
    """
    Extract lot numbers for a specific tract based on its section, township, and range.

    Args:
        legal_desc: The full Lease_LegalDesc string
        section: Section number (e.g., '2')
        township: Township (e.g., '24N')
        range_val: Range (e.g., '86W')

    Returns:
        List of lot numbers as strings, or empty list if no lots found

    Example:
        legal_desc = "T24N-R86W|SEC 2: SW/4NW/4, LOTS 3-4|SEC 3: S/2N/2, LOTS 1-4"
        section = '2'
        township = '24N'
        range_val = '86W'

        Returns: ['3', '4']
    """
    if not legal_desc:
        return []

    # Parse the legal description
    parsed = parse_lease_legal_desc(legal_desc)

    # Build the township-range key - try both with and without direction letters
    # Extract just the number and direction from township/range (e.g., "24N" or "24")
    twp_num = ''.join(filter(str.isdigit, township))
    twp_dir = ''.join(filter(str.isalpha, township))
    rng_num = ''.join(filter(str.isdigit, range_val))
    rng_dir = ''.join(filter(str.isalpha, range_val))

    # Try multiple key formats to match variations in legal description formatting
    possible_keys = [
        f"T{township}-R{range_val}",  # Full format: T19N-R93W
        f"T{twp_num}-R{rng_num}{rng_dir}",  # Missing township dir: T19-R93W
        f"T{twp_num}{twp_dir}-R{rng_num}",  # Missing range dir: T19N-R93
    ]

    # Look up the section in the parsed data
    for twp_rng_key in possible_keys:
        if twp_rng_key in parsed:
            if section in parsed[twp_rng_key]:
                return parsed[twp_rng_key][section].get('lots', [])

    return []


def get_aliquots_for_tract(legal_desc, section, township, range_val):
    """
    Extract aliquot descriptions for a specific tract based on its section, township, and range.

    Args:
        legal_desc: The full Lease_LegalDesc string
        section: Section number (e.g., '2')
        township: Township (e.g., '24N')
        range_val: Range (e.g., '86W')

    Returns:
        List of aliquot descriptions as strings, or empty list if no aliquots found
    """
    if not legal_desc:
        return []

    # Parse the legal description
    parsed = parse_lease_legal_desc(legal_desc)

    # Build the township-range key - try both with and without direction letters
    # Extract just the number and direction from township/range (e.g., "24N" or "24")
    twp_num = ''.join(filter(str.isdigit, township))
    twp_dir = ''.join(filter(str.isalpha, township))
    rng_num = ''.join(filter(str.isdigit, range_val))
    rng_dir = ''.join(filter(str.isalpha, range_val))

    # Try multiple key formats to match variations in legal description formatting
    possible_keys = [
        f"T{township}-R{range_val}",  # Full format: T19N-R93W
        f"T{twp_num}-R{rng_num}{rng_dir}",  # Missing township dir: T19-R93W
        f"T{twp_num}{twp_dir}-R{rng_num}",  # Missing range dir: T19N-R93
    ]

    # Look up the section in the parsed data
    for twp_rng_key in possible_keys:
        if twp_rng_key in parsed:
            if section in parsed[twp_rng_key]:
                return parsed[twp_rng_key][section].get('aliquots', [])

    return []


def get_lots_from_legal_desc(prepared_row):
    """
    Get ONLY lots from Lease_LegalDesc for the specific section.
    Returns only lot parts if any lots are found, otherwise returns empty list.

    Args:
        prepared_row: Dictionary containing prepared row data

    Returns:
        List of lot part dicts, or empty list if no lots found
    """
    raw_row = prepared_row.get('row', {})
    lease_legal_desc = raw_row.get('Lease_LegalDesc', '').strip()
    tract_section = prepared_row.get('section', '')
    tract_township = prepared_row.get('township', '')
    tract_range = prepared_row.get('range', '')
    tract_code = prepared_row.get('tract_code', 'UNKNOWN')

    if not lease_legal_desc:
        return []

    try:
        # Extract lots for this specific tract location
        lots = get_lots_for_tract(
            legal_desc=lease_legal_desc,
            section=tract_section,
            township=tract_township,
            range_val=tract_range
        )

        if lots:
            lot_codes = [f"L{lot_num}" for lot_num in lots]
            lot_parts = [{'type': 'lot', 'label': lot_code} for lot_code in lot_codes]
            arcpy.AddMessage(
                f"  Tract {tract_code}: Found {len(lots)} lot(s) in Lease_LegalDesc for section {tract_section}"
            )
            return lot_parts

    except Exception as e:
        arcpy.AddWarning(f"  Error getting lots from Lease_LegalDesc for tract {tract_code}: {str(e)}")

    return []


def get_all_legal_desc_parts(prepared_row):
    """
    Get BOTH lots AND aliquots from Lease_LegalDesc for the specific section.
    Returns all parts found (both lots and aliquots).

    Args:
        prepared_row: Dictionary containing prepared row data

    Returns:
        List of aliquot part dicts (both lots and aliquots), or empty list if nothing found
    """
    raw_row = prepared_row.get('row', {})
    lease_legal_desc = raw_row.get('Lease_LegalDesc', '').strip()
    tract_section = prepared_row.get('section', '')
    tract_township = prepared_row.get('township', '')
    tract_range = prepared_row.get('range', '')
    tract_code = prepared_row.get('tract_code', 'UNKNOWN')

    if not lease_legal_desc:
        return []

    combined_parts = []

    try:
        # Extract lots for this specific tract location
        lots = get_lots_for_tract(
            legal_desc=lease_legal_desc,
            section=tract_section,
            township=tract_township,
            range_val=tract_range
        )

        # Extract aliquots for this specific tract location
        aliquots = get_aliquots_for_tract(
            legal_desc=lease_legal_desc,
            section=tract_section,
            township=tract_township,
            range_val=tract_range
        )

        # Add lots if present
        if lots:
            lot_codes = [f"L{lot_num}" for lot_num in lots]
            lot_parts = [{'type': 'lot', 'label': lot_code} for lot_code in lot_codes]
            combined_parts.extend(lot_parts)

        # Add aliquots if present
        if aliquots:
            # Convert QQ call to PLSS
            for aliquot_str in aliquots:
                # convert_qq_to_plss always returns (qq_codes, subdivisions_dict)
                qq_codes, subdivisions_dict = convert_qq_to_plss(aliquot_str)

                for qq_code in qq_codes:
                    aliquot_type, aliquot_label, is_lot = parse_aliquot(qq_code)
                    part_dict = {'type': aliquot_type, 'label': aliquot_label}

                    # Add subdivision info if this QQ needs to be subdivided
                    if qq_code in subdivisions_dict:
                        part_dict['subdivisions'] = subdivisions_dict[qq_code]

                    combined_parts.append(part_dict)

        if combined_parts:
            arcpy.AddMessage(
                f"  Tract {tract_code}: Using Lease_LegalDesc - found {len(lots)} lot(s) and {len(aliquots)} aliquot(s)"
            )

    except Exception as e:
        arcpy.AddWarning(f"  Error getting parts from Lease_LegalDesc for tract {tract_code}: {str(e)}")

    return combined_parts


def get_legal_desc_parts(prepared_row, prefer_lots=True):
    """
    DEPRECATED: Use get_lots_from_legal_desc() or get_all_legal_desc_parts() instead.

    Kept for backward compatibility. Routes to appropriate function based on prefer_lots flag.
    """
    if prefer_lots:
        return get_lots_from_legal_desc(prepared_row)
    else:
        return get_all_legal_desc_parts(prepared_row)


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
            try:
                candidate_list.append(f"{int(upper_val, 36):02d}")
            except ValueError:
                pass
        
        for candidate in candidate_list:
            if candidate and candidate not in seen:
                seen.add(candidate)
                variants.append(candidate)
    
    return variants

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
        state_abbr = STATE_ABBREVIATIONS.get(state.upper(), state[:2].upper())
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
    template_fields = [f.name for f in arcpy.ListFields(plss_subset) if f.type not in EXCLUDED_FIELD_TYPES]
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
    batch_size = PLSS_QUERY_BATCH_SIZE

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
                                if batch_processed % PROGRESS_REPORT_INTERVAL_FEATURES == 0:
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
                                
                    if batch_processed > PROGRESS_REPORT_INTERVAL_FEATURES:
                        arcpy.AddMessage(f"    Completed batch {batch_start//batch_size + 1}: added {batch_added} features ({batch_processed} total in selection)")

                if (batch_start // batch_size + 1) % PROGRESS_REPORT_INTERVAL_BATCHES == 0:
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
    field_list = ['SHAPE@', 'PLSSID', 'FRSTDIVID', 'FRSTDIVNO', 'FRSTDIVLAB', 'SECDIVID', 'SECDIVLAB', 'SECDIVTXT', 'SECDIVNO']
    available_fields = [f for f in field_list if f in [field.name for field in arcpy.ListFields(plss_subset)]]
    
    fields = ['SHAPE@', 'PLSSID']
    if 'FRSTDIVID' in available_fields:
        fields.append('FRSTDIVID')
    if 'FRSTDIVNO' in available_fields:
        fields.append('FRSTDIVNO')
    if 'FRSTDIVLAB' in available_fields:
        fields.append('FRSTDIVLAB')
    if 'SECDIVID' in available_fields:
        fields.append('SECDIVID')
    if 'SECDIVLAB' in available_fields:
        fields.append('SECDIVLAB')
    if 'SECDIVTXT' in available_fields:
        fields.append('SECDIVTXT')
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
            
            secdivid = row[fields.index('SECDIVID')] if 'SECDIVID' in fields else None
            secdivlab = row[fields.index('SECDIVLAB')] if 'SECDIVLAB' in fields else None
            secdivtxt = row[fields.index('SECDIVTXT')] if 'SECDIVTXT' in fields else None
            secdivno = row[fields.index('SECDIVNO')] if 'SECDIVNO' in fields else None
            
            # Handle aliquot labels
            sec_label_raw = (secdivlab or '').strip()
            sec_label_key = sec_label_raw.upper() if sec_label_raw else ''
            
            # Handle lots with check multiple fields to identify lots
            lot_label_raw = ''
            is_lot = False
            
            # First check SECDIVID for 'L' pattern (e.g., WY060190N0930W0SN030L4)
            if secdivid:
                import re
                # Look for pattern like L4 or L04 at the end of SECDIVID
                lot_match = re.search(r'L(\d+)$', str(secdivid), re.IGNORECASE)
                if lot_match:
                    lot_label_raw = lot_match.group(1).lstrip('0')  # Remove leading zeros
                    is_lot = True
            
            # Check SECDIVTXT for 'Government Lot'
            if not is_lot and secdivtxt:
                if 'government lot' in str(secdivtxt).lower():
                    is_lot = True
            
            # Check SECDIVLAB for "L X" or "L X" format
            if not lot_label_raw and sec_label_raw and sec_label_raw.upper().startswith('L'):
                lot_match = re.search(r'L\s*(\d+)', sec_label_raw, re.IGNORECASE)
                if lot_match:
                    lot_label_raw = lot_match.group(1)
                    is_lot = True
            
            # Use SECDIVNO if we know it's a lot but don't have the lot number yet
            if not lot_label_raw and secdivno and is_lot:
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
                    try:
                        section_geoms[section_key] = section_geoms[section_key].union(geom)
                    except Exception as e:
                        arcpy.AddWarning(f"Failed to union geometry for section {section_key}: {str(e)}")
                else:
                    section_geoms[section_key] = geom
    
    arcpy.AddMessage(f"Built PLSS lookup index with {len(lookup)} keys across {len(section_geoms)} sections.")
    return lookup, section_geoms

def subdivide_geometry(geom, subdivisions):
    """
    Subdivide a geometry by applying one or more half divisions.

    Args:
        geom: arcpy.Geometry object to subdivide
        subdivisions: list of subdivision directions (e.g., ["N/2", "S/2"])

    Returns:
        Subdivided arcpy.Geometry object

    Example:
        For "S/2N/2SE/4", we get NWSE and NESE with subdivisions=["S/2"]
        This function will take each geometry and return the south half
    """
    if not subdivisions or not geom:
        return geom

    result_geom = geom

    for direction in subdivisions:
        extent = result_geom.extent

        # Create array for clipping polygon coordinates
        array = arcpy.Array()

        if direction == "N/2":
            # North half - top half of the geometry
            array.add(arcpy.Point(extent.XMin, extent.YMin + (extent.height / 2)))
            array.add(arcpy.Point(extent.XMax, extent.YMin + (extent.height / 2)))
            array.add(arcpy.Point(extent.XMax, extent.YMax))
            array.add(arcpy.Point(extent.XMin, extent.YMax))
            array.add(arcpy.Point(extent.XMin, extent.YMin + (extent.height / 2)))

        elif direction == "S/2":
            # South half - bottom half of the geometry
            array.add(arcpy.Point(extent.XMin, extent.YMin))
            array.add(arcpy.Point(extent.XMax, extent.YMin))
            array.add(arcpy.Point(extent.XMax, extent.YMin + (extent.height / 2)))
            array.add(arcpy.Point(extent.XMin, extent.YMin + (extent.height / 2)))
            array.add(arcpy.Point(extent.XMin, extent.YMin))

        elif direction == "E/2":
            # East half - right half of the geometry
            array.add(arcpy.Point(extent.XMin + (extent.width / 2), extent.YMin))
            array.add(arcpy.Point(extent.XMax, extent.YMin))
            array.add(arcpy.Point(extent.XMax, extent.YMax))
            array.add(arcpy.Point(extent.XMin + (extent.width / 2), extent.YMax))
            array.add(arcpy.Point(extent.XMin + (extent.width / 2), extent.YMin))

        elif direction == "W/2":
            # West half - left half of the geometry
            array.add(arcpy.Point(extent.XMin, extent.YMin))
            array.add(arcpy.Point(extent.XMin + (extent.width / 2), extent.YMin))
            array.add(arcpy.Point(extent.XMin + (extent.width / 2), extent.YMax))
            array.add(arcpy.Point(extent.XMin, extent.YMax))
            array.add(arcpy.Point(extent.XMin, extent.YMin))
        else:
            # Unknown direction, skip
            continue

        # Create clip polygon and intersect with current geometry
        try:
            clip_polygon = arcpy.Polygon(array, result_geom.spatialReference)
            intersected = result_geom.intersect(clip_polygon, ESRI_GEOMETRY_INTERSECTION)
            # Validate the result is not empty or invalid (check area > 0 for valid geometry)
            if intersected is not None and intersected.area > 0:
                result_geom = intersected
            # If intersection failed or is empty, keep the original geometry
        except Exception as e:
            # If intersection fails, log but keep original geometry
            arcpy.AddWarning(f"Geometry intersection failed for subdivision {direction}: {str(e)}")

    return result_geom


def try_match_aliquot(plss_lookup, section_geoms, plssid, section_codes,
                      aliquot_type, aliquot_label, match_attempts, plss_subset=None, subdivisions=None):
    """
    Try to match a single aliquot using the in-memory PLSS lookup.
    Note: plss_subset parameter is kept for backward compatibility but not used.

    Args:
        plss_lookup: Dictionary mapping (plssid, section_code, qq_code) to geometries
        section_geoms: Dictionary mapping (plssid, section_code) to section geometries
        plssid: PLSS ID string
        section_codes: List of section codes to try
        aliquot_type: Type of aliquot ('lot' or 'aliquot')
        aliquot_label: Label/code for the aliquot
        match_attempts: List to track match attempts
        plss_subset: (deprecated) PLSS subset layer
        subdivisions: Optional list of subdivision directions (e.g., ["S/2", "N/2"]) for sub-QQ divisions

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
        # Parent subdivision matching removed - use section fallback instead to trigger legal description parsing
    
    if not section_codes:
        section_codes = [None]
    elif None not in section_codes:
        section_codes = section_codes + [None]
    
    # Try None section code first (most flexible)
    section_code_list = [None] + [sc for sc in section_codes if sc is not None]
    
    for section_code in section_code_list:
        for label_key, method, is_lot in candidates:
            # For lots, try multiple key formats:
            # 1. "LOT_3" format (when label_key is just the number)
            # 2. "L3" format (QQ format, when label_key starts with L)
            if is_lot:
                # Try LOT_ prefix format first ("LOT_3")
                full_key = (plssid, section_code, f"LOT_{label_key}")
                match_attempts.append(f"{plssid}|{section_code}|LOT_{label_key}")
                if full_key in plss_lookup:
                    for geom, label in plss_lookup[full_key]:
                        # Apply subdivisions if needed
                        if subdivisions:
                            geom = subdivide_geometry(geom, subdivisions)
                        geometries.append(geom)
                        matched_labels.append(label)
                    if geometries:
                        return geometries, matched_labels, method

                # Also try QQ format if label_key starts with L ("L3")
                if label_key.startswith('L'):
                    full_key_qq = (plssid, section_code, label_key)
                    match_attempts.append(f"{plssid}|{section_code}|{label_key}")
                    if full_key_qq in plss_lookup:
                        for geom, label in plss_lookup[full_key_qq]:
                            # Apply subdivisions if needed
                            if subdivisions:
                                geom = subdivide_geometry(geom, subdivisions)
                            geometries.append(geom)
                            matched_labels.append(label)
                        if geometries:
                            return geometries, matched_labels, method
            else:
                # For non-lots, use label_key as-is
                full_key = (plssid, section_code, label_key)
                match_attempts.append(f"{plssid}|{section_code}|{label_key}")
                if full_key in plss_lookup:
                    for geom, label in plss_lookup[full_key]:
                        # Apply subdivisions if needed
                        if subdivisions:
                            geom = subdivide_geometry(geom, subdivisions)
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

# ============================================================================
# CSV and Output Setup Functions
# ============================================================================

def find_field_case_insensitive(field_name, field_objects):
    """
    Find a field in a list of field objects using case-insensitive matching.

    Args:
        field_name: The field name to search for (string)
        field_objects: List of arcpy.Field objects or list of field name strings

    Returns:
        The actual field name (with correct case) if found, None otherwise
    """
    field_name_upper = field_name.upper()

    # Handle list of field objects (from arcpy.ListFields)
    if field_objects and hasattr(field_objects[0], 'name'):
        for field in field_objects:
            if field.name.upper() == field_name_upper:
                return field.name
    # Handle list of field name strings
    else:
        for field in field_objects:
            if field.upper() == field_name_upper:
                return field

    return None


def read_csv_columns(csv_path):
    """Read CSV header and return column names."""
    try:
        with open(csv_path, 'r', encoding='utf-8-sig') as f:
            reader = csv.DictReader(f)
            return list(reader.fieldnames) if reader.fieldnames else []
    except FileNotFoundError:
        arcpy.AddError(f"CSV file not found: {csv_path}")
        raise
    except IOError as e:
        arcpy.AddError(f"Error reading CSV file {csv_path}: {str(e)}")
        raise
    except Exception as e:
        arcpy.AddError(f"Unexpected error reading CSV columns from {csv_path}: {str(e)}")
        raise

def normalize_feature_service_url(url):
    """Ensure feature service URL points to a specific layer."""
    if not (url.startswith('http://') or url.startswith('https://')):
        return url, False
    
    # If URL doesn't end with a layer number, add /0 (default layer)
    if not url.split('/')[-1].isdigit():
        if not url.endswith('/'):
            url = url + '/0'
        else:
            url = url + '0'
    
    return url, True

def setup_output_feature_class(output_fc, append_mode, plss_layer):
    """Setup output feature class based on append mode."""
    output_fc, is_feature_service = normalize_feature_service_url(output_fc)
    
    if is_feature_service:
        arcpy.AddMessage(f"Using hosted feature service: {output_fc}")
    
    output_exists = arcpy.Exists(output_fc)
    
    if output_exists:
        arcpy.AddMessage(f"Output feature class/service exists: {output_fc}")
        if append_mode == "TRUNCATE_APPEND":
            arcpy.AddMessage("Truncating existing features...")
            try:
                arcpy.management.TruncateTable(output_fc)
            except Exception as e:
                arcpy.AddWarning(f"Could not truncate table (may not be supported for feature services): {str(e)}")
        elif append_mode == "CREATE_NEW":
            if not is_feature_service:
                arcpy.AddMessage("Deleting and recreating feature class...")
                arcpy.management.Delete(output_fc)
                output_exists = False
            else:
                arcpy.AddMessage("Feature service cannot be deleted. Using TRUNCATE_APPEND instead.")
                try:
                    arcpy.management.TruncateTable(output_fc)
                except Exception as e:
                    arcpy.AddWarning(f"Could not truncate feature service: {str(e)}")
        elif append_mode == "APPEND":
            arcpy.AddMessage("Appending to existing features...")
    else:
        if not is_feature_service:
            arcpy.AddMessage(f"Output feature class does not exist. Creating: {output_fc}")
        else:
            arcpy.AddError(f"Feature service does not exist or is not accessible: {output_fc}")
            raise Exception(f"Cannot access feature service: {output_fc}")
    
    # Create feature class if needed (only for local feature classes, not feature services)
    if (not output_exists or append_mode == "CREATE_NEW") and not is_feature_service:
        # Try to get spatial reference from plss_layer if it's a local layer
        # If it's a URL, use None (will use default or get from existing data)
        spatial_ref = None
        if plss_layer and not (plss_layer.startswith('http://') or plss_layer.startswith('https://')):
            try:
                spatial_ref = arcpy.Describe(plss_layer).spatialReference
            except Exception as e:
                arcpy.AddWarning(f"Could not get spatial reference from plss_layer: {str(e)}")
                spatial_ref = None
        
        output_workspace = os.path.dirname(output_fc)
        output_name = os.path.basename(output_fc)
        
        arcpy.management.CreateFeatureclass(
            out_path=output_workspace,
            out_name=output_name,
            geometry_type="POLYGON",
            spatial_reference=spatial_ref
        )
    
    return output_fc, is_feature_service, output_exists

def add_fields_to_output(output_fc, csv_columns, is_feature_service, output_exists=True):
    """Skip field addition - all fields already exist in output feature class/service."""
    # All fields are already present in the output, so we skip field addition entirely
    existing_fields = [f.name for f in arcpy.ListFields(output_fc)]
    arcpy.AddMessage(f"Existing fields in output: {len(existing_fields)}")
    arcpy.AddMessage("Skipping field addition - all fields already exist in output.")

def get_existing_lease_codes(output_fc, append_mode):
    """Check for existing lease codes in APPEND mode."""
    existing_lease_codes = set()
    if append_mode == "APPEND":
        arcpy.AddMessage("Checking for existing lease codes...")
        field_names = [f.name for f in arcpy.ListFields(output_fc)]
        field_names_upper = {name.upper(): name for name in field_names}
        
        lease_code_field = None
        if 'LEASE_CODE' in field_names_upper:
            lease_code_field = field_names_upper['LEASE_CODE']
        
        if lease_code_field:
            with arcpy.da.SearchCursor(output_fc, [lease_code_field]) as search_cur:
                for row in search_cur:
                    if row[0]:
                        existing_lease_codes.add(row[0])
            arcpy.AddMessage(f"Found {len(existing_lease_codes)} existing leases using field '{lease_code_field}'.")
        else:
            arcpy.AddWarning("Lease_Code field not found in output feature class (case-insensitive search)")
    
    return existing_lease_codes

# ============================================================================
# CSV Row Processing Functions
# ============================================================================

def parse_township_range(township, range_val):
    """Parse township and range values, return (twp_num, twp_dir, rng_num, rng_dir) or None if invalid."""
    twp_num = ''.join(filter(str.isdigit, township))
    twp_dir = 'N' if 'N' in township else 'S'
    rng_num = ''.join(filter(str.isdigit, range_val))
    rng_dir = 'E' if 'E' in range_val else 'W'
    
    if not twp_num or not rng_num or not twp_dir or not rng_dir:
        return None
    
    return twp_num, twp_dir, rng_num, rng_dir

def parse_aliquot_parts(qtr_calls):
    """Parse and validate Tract_QtrCall, return (aliquot_parts, has_error, error_message)."""
    qtr_calls_upper = qtr_calls.upper() if qtr_calls else ''
    has_error = False
    error_message = ''
    aliquot_parts = []
    
    if not qtr_calls or not qtr_calls.strip():
        has_error = True
        error_message = "Tract_QtrCall is empty"
    elif qtr_calls_upper in ['LEGAL']:
        has_error = True
        error_message = f"Tract_QtrCall contains '{qtr_calls}' (using whole section)"
    elif qtr_calls_upper in ['ALL']:
        has_error = True
        error_message = f"Tract_QtrCall contains '{qtr_calls}' (using whole section)"
    else:
        # Try to parse aliquots
        aliquot_parts_raw = [q.strip() for q in qtr_calls.split('|') if q.strip()]
        for aliquot_str in aliquot_parts_raw:
            # Convert to QQ codes for matching against QQ layer
            # convert_qq_to_plss always returns (qq_codes, subdivisions_dict)
            qq_codes, subdivisions_dict = convert_qq_to_plss(aliquot_str)

            if qq_codes:
                # Add each QQ code as a separate part to match
                for qq_code in qq_codes:
                    is_lot = qq_code.startswith('L')
                    part_dict = {
                        'type': 'lot' if is_lot else 'aliquot',
                        'label': qq_code,
                        'raw': aliquot_str,
                        'qq_code': qq_code
                    }
                    # Add subdivision info if this QQ needs to be subdivided
                    if qq_code in subdivisions_dict:
                        part_dict['subdivisions'] = subdivisions_dict[qq_code]
                    aliquot_parts.append(part_dict)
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
    
    return aliquot_parts, has_error, error_message

def prepare_csv_row(raw_row, state, meridian_map, existing_lease_codes, append_mode, stats, skipped_records):
    """Prepare a single CSV row for processing. Returns prepared dict or None if skipped."""
    section = raw_row.get('Tract_Section', '').strip()
    state_val = raw_row.get('Lease_State', '').strip()
    township = raw_row.get('Tract_Township', '').strip()
    range_val = raw_row.get('Tract_Range', '').strip()
    qtr_calls = raw_row.get('Tract_QtrCall', '').strip()
    tract_code = raw_row.get('Tract_Code', '').strip()
    lease_code = raw_row.get('Lease_Code', '').strip()
    
    # Validate required fields
    if not section or not state_val:
        stats['skipped'] += 1
        skipped_records['missing_section_or_state']['count'] += 1
        skipped_records['missing_section_or_state']['examples'].append({
            'lease_code': lease_code,
            'tract_code': tract_code,
            'section': section or '(empty)',
            'state': state_val or '(empty)',
            'township': township,
            'range': range_val
        })
        return None
    
    # Check for existing lease code in APPEND mode
    if append_mode == "APPEND" and lease_code in existing_lease_codes:
        stats['skipped'] += 1
        skipped_records['existing_lease_code']['count'] += 1
        skipped_records['existing_lease_code']['examples'].append({
            'lease_code': lease_code,
            'tract_code': tract_code,
            'section': section,
            'township': township,
            'range': range_val,
            'state': state_val
        })
        return None
    
    # Check if state is supported
    if state_val not in meridian_map:
        stats['skipped'] += 1
        skipped_records['unsupported_state']['count'] += 1
        skipped_records['unsupported_state']['examples'].append({
            'lease_code': lease_code,
            'tract_code': tract_code,
            'section': section,
            'township': township,
            'range': range_val,
            'state': state_val or '(empty)'
        })
        return None
    
    # Parse township and range
    parsed = parse_township_range(township, range_val)
    if not parsed:
        stats['skipped'] += 1
        skipped_records['invalid_township_range']['count'] += 1
        skipped_records['invalid_township_range']['examples'].append({
            'lease_code': lease_code,
            'tract_code': tract_code,
            'section': section,
            'township': township or '(empty)',
            'range': range_val or '(empty)',
            'parsed_twp_num': parsed[0] if parsed else '(empty)',
            'parsed_twp_dir': parsed[1] if parsed else '(empty)',
            'parsed_rng_num': parsed[2] if parsed else '(empty)',
            'parsed_rng_dir': parsed[3] if parsed else '(empty)',
            'state': state_val
        })
        return None
    
    twp_num, twp_dir, rng_num, rng_dir = parsed
    
    # Get state abbreviation and meridian
    state_abbr, meridian = meridian_map[state_val]
    plssid, _ = build_plss_ids(state_abbr, meridian, twp_num, twp_dir, rng_num, rng_dir, section, '')
    
    # Parse aliquot parts
    aliquot_parts, has_error, error_message = parse_aliquot_parts(qtr_calls)
    section_codes = build_section_code_variants(section)
    
    return {
        'row': raw_row,
        'tract_code': tract_code,
        'lease_code': lease_code,
        'section': section,
        'section_codes': section_codes,
        'state': state_val,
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
    }

def read_and_prepare_csv_rows(csv_path, meridian_map, existing_lease_codes, append_mode, stats, skipped_records):
    """Read CSV file and prepare rows for processing."""
    prepared_rows = []
    needed_areas = set()
    seen_rows = set()
    duplicate_count = 0

    try:
        with open(csv_path, 'r', encoding='utf-8-sig') as f:
            reader = csv.DictReader(f)
            if not reader.fieldnames:
                arcpy.AddError(f"CSV file has no columns: {csv_path}")
                return prepared_rows, needed_areas

            for raw_row in reader:
                stats['total'] += 1

                # Check for exact duplicates
                row_tuple = tuple(sorted((k, str(v).strip() if v else '') for k, v in raw_row.items()))
                row_hash = hash(row_tuple)

                if row_hash in seen_rows:
                    duplicate_count += 1
                    stats['skipped'] += 1
                    skipped_records['duplicate']['count'] += 1
                    skipped_records['duplicate']['examples'].append({
                        'lease_code': raw_row.get('Lease_Code', ''),
                        'tract_code': raw_row.get('Tract_Code', ''),
                        'section': raw_row.get('Tract_Section', ''),
                        'township': raw_row.get('Tract_Township', ''),
                        'range': raw_row.get('Tract_Range', '')
                    })
                    continue

                seen_rows.add(row_hash)

                # Prepare row
                prepared = prepare_csv_row(raw_row, None, meridian_map, existing_lease_codes, append_mode, stats, skipped_records)
                if prepared:
                    prepared_rows.append(prepared)
                    needed_areas.add((
                        prepared['state_abbr'],
                        prepared['meridian'],
                        prepared['twp_num'],
                        prepared['twp_dir'],
                        prepared['rng_num'],
                        prepared['rng_dir']
                    ))
    except FileNotFoundError:
        arcpy.AddError(f"CSV file not found: {csv_path}")
        raise
    except IOError as e:
        arcpy.AddError(f"Error reading CSV file {csv_path}: {str(e)}")
        raise
    except csv.Error as e:
        arcpy.AddError(f"CSV parsing error in {csv_path}: {str(e)}")
        raise
    except Exception as e:
        arcpy.AddError(f"Unexpected error processing CSV {csv_path}: {str(e)}")
        raise

    if duplicate_count > 0:
        arcpy.AddMessage(f"Removed {duplicate_count} exact duplicate row(s) from input data.")

    return prepared_rows, needed_areas

# ============================================================================
# Field Mapping Functions
# ============================================================================

def build_field_mappings(output_fc, csv_columns):
    """Build mappings between CSV columns and feature service fields."""
    existing_field_names = [f.name for f in arcpy.ListFields(output_fc)]
    csv_to_fs_field_map = {}
    existing_field_names_upper = {name.upper(): name for name in existing_field_names}
    
    for csv_col in csv_columns:
        if csv_col:
            # Try exact match first
            if csv_col in existing_field_names:
                csv_to_fs_field_map[csv_col] = csv_col
            # Try case-insensitive match
            elif csv_col.upper() in existing_field_names_upper:
                fs_field_name = existing_field_names_upper[csv_col.upper()]
                csv_to_fs_field_map[csv_col] = fs_field_name
    
    # Build cursor_fields using exact feature service field names
    cursor_fields = ['SHAPE@']  # Always include geometry
    cursor_fields_upper = {'SHAPE@'}  # Track added fields case-insensitively
    
    # Add CSV columns that exist in feature service
    for csv_col in csv_columns:
        if csv_col and csv_col in csv_to_fs_field_map:
            fs_field_name = csv_to_fs_field_map[csv_col]
            if fs_field_name.upper() not in cursor_fields_upper:
                cursor_fields.append(fs_field_name)
                cursor_fields_upper.add(fs_field_name.upper())
    
    # Add custom fields that exist (case-insensitive check to avoid duplicates)
    custom_field_names = ['section', 'township', 'range', 'state', 'match_method', 
                          'match_quality', 'process_date', 'debug_info']
    for field_name in custom_field_names:
        # Check if field exists (case-insensitive)
        field_found = None
        for existing_field in existing_field_names:
            if existing_field.upper() == field_name.upper():
                field_found = existing_field
                break
        
        if field_found and field_found.upper() not in cursor_fields_upper:
            cursor_fields.append(field_found)
            cursor_fields_upper.add(field_found.upper())
    
    # Create reverse mapping: FS field name -> CSV column name
    fs_field_to_csv_map = {fs_field: csv_col for csv_col, fs_field in csv_to_fs_field_map.items()}
    
    return cursor_fields, csv_to_fs_field_map, fs_field_to_csv_map

# ============================================================================
# Geometry Matching and Row Building Functions
# ============================================================================

def determine_match_quality(match_methods, error_messages, stats, qtr_calls_list=None):
    """Determine match quality based on match methods and errors."""
    # Check if any qtr_calls was "ALL" (case-insensitive) - optimized check
    if qtr_calls_list:
        for qc in qtr_calls_list:
            if qc and str(qc).strip().upper() == 'ALL':
                match_quality = MATCH_QUALITY_ALL
                stats['ALL_match'] += 1
                return match_quality

    # Check error messages for "ALL" indicator (only if qtr_calls_list didn't have it)
    if error_messages:
        for em in error_messages:
            em_str = str(em).upper()
            if "contains 'ALL'" in em_str:
                match_quality = MATCH_QUALITY_ALL
                stats['ALL_match'] += 1
                return match_quality
        # If error messages exist but no "ALL", it's an error
        match_quality = MATCH_QUALITY_LEGAL_OR_EMPTY
        stats['section_fallback'] += 1
        return match_quality

    # Standard match quality determination
    if not match_methods:
        match_quality = MATCH_QUALITY_MIXED
        return match_quality

    # Check if we used parsing logic (indicated by "from Lease_LegalDesc" in some methods)
    has_parsing_logic = any("from Lease_LegalDesc" in m for m in match_methods)

    # If we used parsing logic at all, quality is always "Mixed"
    # (Legal Description field is less structured and prone to edge cases)
    if has_parsing_logic:
        match_quality = MATCH_QUALITY_FROM_LEASE_DESC
        return match_quality

    # Check what types of matches we have
    has_exact = any(m.startswith("Exact") for m in match_methods)
    has_parent = any("Parent" in m for m in match_methods)
    all_section = all("Section" in m for m in match_methods)


    if has_exact:
        # We have at least one exact match - use "Exact" quality
        match_quality = MATCH_QUALITY_EXACT
        stats['exact_match'] += 1
    elif has_parent:
        # We have parent matches but no exact matches
        match_quality = MATCH_QUALITY_PARENT
        stats['parent_match'] += 1
    elif all_section:
        # ALL methods are section fallbacks - this is a data mismatch
        match_quality = MATCH_QUALITY_SECTION_MISMATCH
        stats['section_fallback'] += 1
    else:
        # Mixed or unknown
        match_quality = MATCH_QUALITY_MIXED

    return match_quality

def build_row_data(cursor_fields, fs_field_to_csv_map, representative_row, 
                   final_geom, section, township, range_val, state, 
                   all_matched_labels, match_quality, process_date, debug_info,
                   tract_codes_str, qtr_calls_str):
    """Build row data for insertion into output feature class."""
    row_data = []
    for field_name in cursor_fields:
        field_name_lower = field_name.lower()
        if field_name == 'SHAPE@':
            row_data.append(final_geom)
        elif field_name in fs_field_to_csv_map:
            csv_col = fs_field_to_csv_map[field_name]
            # For combined fields, use combined values
            if field_name_lower == 'tract_code' or csv_col == 'Tract_Code':
                row_data.append(tract_codes_str)
            elif field_name_lower == 'tract_qtrcall' or csv_col == 'Tract_QtrCall':
                row_data.append(qtr_calls_str)
            else:
                value = representative_row.get(csv_col, '')
                if value is None or value == '':
                    row_data.append(None)
                elif value:
                    row_data.append(str(value).strip())
                else:
                    row_data.append('')
        elif field_name_lower == 'section':
            row_data.append(section)
        elif field_name_lower == 'township':
            row_data.append(township)
        elif field_name_lower == 'range':
            row_data.append(range_val)
        elif field_name_lower == 'state':
            row_data.append(state)
        elif field_name_lower == 'match_method':
            row_data.append(f"Matched: {', '.join(list(set(all_matched_labels)))}" if all_matched_labels else "Section")
        elif field_name_lower == 'match_quality':
            row_data.append(match_quality)
        elif field_name_lower == 'process_date':
            row_data.append(process_date)
        elif field_name_lower == 'debug_info':
            row_data.append(debug_info)
        else:
            row_data.append(None)
    
    return row_data

def process_grouped_rows(group_key, group_rows, plss_lookup, section_geoms, 
                        process_date, stats, match_quality_counts, failed_matches,
                        cursor_fields, fs_field_to_csv_map, plss_subset=None):
    """Process a group of rows and match geometries. Returns (matched, unmatched_info)."""
    lease_code, township, range_val, section = group_key
    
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
            section_geom = section_geoms.get(section_key)
            if section_geom:
                all_geometries.append(section_geom)
                all_matched_labels.append(f"Section {section} (error: {prepared.get('error_message', 'Unknown')})")
                match_methods.append("Section Fallback (Error)")
        else:
            # PRIMARY - Try Tract_QtrCall aliquots (old/main logic)
            # If we get section fallbacks or no matches, use Lease_LegalDesc parsing as fallback
            # If both sources are used, match quality is "Mixed"
            try:
                # Track geometries found for this tract
                tract_geometries = []
                tract_labels = []
                tract_methods = []
                used_main_logic = False
                used_parsing_logic = False
                has_section_fallback = False

                # STEP 1: PRIMARY - Try Tract_QtrCall aliquots (main/old logic)
                aliquot_parts = prepared.get('aliquot_parts', [])
                main_geometries = []
                main_labels = []
                main_methods = []
                
                arcpy.AddMessage(f"  Tract {prepared['tract_code']}: [MAIN LOGIC] Trying {len(aliquot_parts)} aliquot(s) from Tract_QtrCall")
                
                for part in aliquot_parts:
                    # Get subdivisions if this part has sub-QQ divisions
                    subdivisions = part.get('subdivisions', None)
                    geometries, labels, method = try_match_aliquot(
                        plss_lookup,
                        section_geoms,
                        prepared['plssid'],
                        prepared['section_codes'],
                        part['type'],
                        part['label'],
                        match_attempts,
                        plss_subset,
                        subdivisions
                    )
                    if geometries:
                        # Track if we got section fallback
                        if method == "Section Fallback":
                            has_section_fallback = True
                            arcpy.AddMessage(f"    [MAIN] Section fallback for {part.get('label')} - will try parsing logic")
                        else:
                            main_geometries.extend(geometries)
                            main_labels.extend(labels)
                            if method not in main_methods:
                                main_methods.append(method)
                            arcpy.AddMessage(f"    [MAIN] Matched {part.get('label')}: {len(geometries)} geometry using {method}")
                
                # Add main logic results (but not section fallbacks yet)
                if main_geometries:
                    tract_geometries.extend(main_geometries)
                    tract_labels.extend(main_labels)
                    for method in main_methods:
                        tract_methods.append(method)
                    used_main_logic = True
                    arcpy.AddMessage(f"  Tract {prepared['tract_code']}: [MAIN LOGIC] Matched {len(main_geometries)} geometry from Tract_QtrCall")

                # STEP 2: FALLBACK - If we got section fallbacks or no matches, use Lease_LegalDesc parsing
                if has_section_fallback or not tract_geometries:
                    legal_desc_parts = get_all_legal_desc_parts(prepared)  # Get BOTH lots and aliquots
                    
                    if legal_desc_parts:
                        arcpy.AddMessage(f"  Tract {prepared['tract_code']}: [PARSING LOGIC] Using Lease_LegalDesc as fallback - found {len(legal_desc_parts)} part(s)")
                        
                        parsing_geometries = []
                        parsing_labels = []
                        parsing_methods = []
                        
                        for legal_part in legal_desc_parts:
                            # Get subdivisions if this part has sub-QQ divisions
                            subdivisions = legal_part.get('subdivisions', None)
                            geometries, labels, method = try_match_aliquot(
                                plss_lookup,
                                section_geoms,
                                prepared['plssid'],
                                prepared['section_codes'],
                                legal_part['type'],
                                legal_part['label'],
                                match_attempts,
                                plss_subset,
                                subdivisions
                            )
                            if geometries:
                                # Skip section fallback - we want exact matches from parsing
                                if method == "Section Fallback":
                                    continue
                                
                                parsing_geometries.extend(geometries)
                                parsing_labels.extend(labels)
                                if method not in parsing_methods:
                                    parsing_methods.append(method)
                                part_type = "lot" if legal_part.get('type') == 'lot' else "aliquot"
                                arcpy.AddMessage(f"    [PARSING] Matched {part_type} {legal_part['label']}: {len(geometries)} geometry using {method}")
                        
                        # Add parsing logic results
                        if parsing_geometries:
                            tract_geometries.extend(parsing_geometries)
                            tract_labels.extend(parsing_labels)
                            for method in parsing_methods:
                                tract_methods.append(f"{method} (from Lease_LegalDesc)")
                            used_parsing_logic = True
                            # Track if we matched any lots
                            if any(p.get('type') == 'lot' for p in legal_desc_parts):
                                stats['lot_match'] = stats.get('lot_match', 0) + 1
                            arcpy.AddMessage(f"  Tract {prepared['tract_code']}: [PARSING LOGIC] Matched {len(parsing_geometries)} geometry from Lease_LegalDesc")
                
                # Mark if we used both sources (for match quality determination)
                if used_main_logic and used_parsing_logic:
                    arcpy.AddMessage(f"  Tract {prepared['tract_code']}: Used both main logic and parsing logic - match quality will be 'Mixed'")

                # Summary: Show what was combined for this tract
                if tract_geometries:
                    unique_labels = list(set(tract_labels))
                    source_info = []
                    if used_main_logic:
                        source_info.append("main logic")
                    if used_parsing_logic:
                        source_info.append("parsing logic")
                    source_str = " + ".join(source_info) if source_info else "unknown"
                    arcpy.AddMessage(f"  Tract {prepared['tract_code']}: FINAL - Combined {len(tract_geometries)} geometry from {len(unique_labels)} matched feature(s) using {source_str}: {', '.join(unique_labels[:5])}")
                else:
                    arcpy.AddWarning(f"  Tract {prepared['tract_code']}: Both main logic and parsing logic failed - will fall back to section")
                    # Actually implement the section fallback
                    section_key = (prepared['plssid'], prepared['section_codes'][0] if prepared['section_codes'] else None)
                    section_geom = section_geoms.get(section_key)
                    if section_geom:
                        tract_geometries.append(section_geom)
                        tract_labels.append(f"Section {section} (both logics failed)")
                        tract_methods.append("Section Fallback (Both Logics Failed)")

                # Add this tract's results to the overall results
                all_geometries.extend(tract_geometries)
                all_matched_labels.extend(tract_labels)
                for method in tract_methods:
                    if method not in match_methods:
                        match_methods.append(method)

            except Exception as e:
                arcpy.AddWarning(f"  Error in aliquot/lot matching for tract {prepared['tract_code']}: {str(e)}")
                # Fall back to original aliquot_parts
                for part in prepared['aliquot_parts']:
                    # Get subdivisions if this part has sub-QQ divisions
                    subdivisions = part.get('subdivisions', None)
                    geometries, labels, method = try_match_aliquot(
                        plss_lookup,
                        section_geoms,
                        prepared['plssid'],
                        prepared['section_codes'],
                        part['type'],
                        part['label'],
                        match_attempts,
                        plss_subset,
                        subdivisions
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
                try:
                    final_geom = final_geom.union(geom)
                except Exception as e:
                    arcpy.AddWarning(f"Failed to union geometries for tract: {str(e)}")
                    # Continue with partial geometry
        
        # Determine match quality
        match_quality = determine_match_quality(match_methods, error_messages, stats, all_qtr_calls)
        match_quality_counts[match_quality] = match_quality_counts.get(match_quality, 0) + 1
        
        # Build debug info
        debug_parts = []
        if error_messages:
            debug_parts.append(f"Errors: {', '.join(set(error_messages))}")
        if match_methods:
            debug_parts.append(f"Methods: {', '.join(set(match_methods))}")
        debug_parts.append(f"Attempts: {len(match_attempts)}")
        debug_info = "; ".join(debug_parts)
        
        # Combine tract codes and qtr calls
        tract_codes_str = ", ".join(set(all_tract_codes))
        qtr_calls_str = " | ".join(set([qc for qc in all_qtr_calls if qc]))
        
        # Build row data
        row_data = build_row_data(
            cursor_fields, fs_field_to_csv_map, representative_row,
            final_geom, section, township, range_val, group_rows[0]['state'],
            all_matched_labels, match_quality, process_date, debug_info,
            tract_codes_str, qtr_calls_str
        )
        
        return True, row_data, None
    else:
        # No match found
        stats['no_match'] += 1
        if len(failed_matches) < 10:
            failed_matches.append({
                'lease': lease_code,
                'section': section,
                'township': township,
                'range': range_val,
                'tracts': list(set(all_tract_codes)),
                'attempts': len(match_attempts)
            })
        
        # Return unmatched info for retry
        unmatched_info = {
            'group_key': group_key,
            'group_rows': group_rows,
            'representative_row': representative_row,
            'all_tract_codes': all_tract_codes,
            'all_qtr_calls': all_qtr_calls
        }
        
        return False, None, unmatched_info

# ============================================================================
# Main Processing Functions
# ============================================================================

def process_state_rows_with_cursor(state, state_rows, plss_layer, needed_areas_by_state, 
                                   process_date, stats, match_quality_counts, failed_matches,
                                   cursor_fields, fs_field_to_csv_map, cursor):
    """Process rows for a single state using the provided cursor (for better performance)."""
    if state not in PLSS_LAYERS:
        arcpy.AddWarning(f"No PLSS layer configured for state: {state}. Skipping {len(state_rows)} records.")
        return []
    
    plss_layer_url = PLSS_LAYERS[state]
    arcpy.AddMessage(f"\n{'=' * 80}")
    arcpy.AddMessage(f"Processing {len(state_rows)} {state} records using PLSS layer: {plss_layer_url}")
    
    # Create PLSS subset for this state
    state_needed_areas = needed_areas_by_state[state]
    plss_subset = create_plss_subset(plss_layer_url, state_needed_areas)
    if not plss_subset:
        arcpy.AddWarning(f"Could not create PLSS subset for {state}. Skipping {len(state_rows)} records.")
        return []
    
    plss_lookup, section_geoms = build_plss_index(plss_subset)

    # Build field index map once for performance (avoid repeated O(n) lookups)
    field_index_map = {f.upper(): i for i, f in enumerate(cursor_fields)}

    # Group prepared rows by (Lease_Code, Township, Range, Section)
    grouped_rows = defaultdict(list)
    for prepared in state_rows:
        group_key = (
            prepared['lease_code'],
            prepared['township'],
            prepared['range'],
            prepared['section']
        )
        grouped_rows[group_key].append(prepared)
    
    unmatched_records = []
    processed_count = 0
    import time
    start_time = time.time()
    
    for group_key, group_rows in grouped_rows.items():
        lease_code, township, range_val, section = group_key
        processed_count += 1
        
        elapsed = time.time() - start_time
        arcpy.AddMessage(f"\n[{processed_count}] Processing Lease {lease_code} - Sec {section}, T{township}, R{range_val} ({len(group_rows)} tract(s), {elapsed:.1f}s elapsed)")
        
        try:
            matched, row_data, unmatched_info = process_grouped_rows(
                group_key, group_rows, plss_lookup, section_geoms,
                process_date, stats, match_quality_counts, failed_matches,
                cursor_fields, fs_field_to_csv_map, plss_subset
            )
            
            if matched:
                cursor.insertRow(row_data)
                lease_code, township, range_val, section = group_key
                # Safely get match_quality if it exists in cursor_fields (using pre-built index map)
                quality_idx = field_index_map.get('MATCH_QUALITY', -1)
                if quality_idx >= 0:
                    quality_value = row_data[quality_idx] if quality_idx < len(row_data) else 'N/A'
                    arcpy.AddMessage(f"    MATCHED - Quality: {quality_value}, Geometries: 1")
                else:
                    arcpy.AddMessage(f"    MATCHED - Geometries: 1")
            else:
                unmatched_records.append(unmatched_info)
                arcpy.AddMessage(f"    NO MATCH")
                
        except Exception as e:
            arcpy.AddError(f"Error processing lease {lease_code}, section {section}: {str(e)}")
            import traceback
            arcpy.AddError(traceback.format_exc())
            stats['errors'] += 1
    
    return unmatched_records

def retry_unmatched_with_meridian(unmatched_records, state, meridian, plss_layer,
                                  process_date, stats, match_quality_counts,
                                  cursor_fields, fs_field_to_csv_map, output_fc):
    """Retry unmatched records with a different meridian."""
    if not unmatched_records:
        return 0
    
    arcpy.AddMessage(f"\n{'=' * 80}")
    arcpy.AddMessage(f"Retrying {len(unmatched_records)} unmatched {state} records with meridian {meridian}...")
    
    # Rebuild prepared rows with new meridian
    prepared_rows = []
    needed_areas = set()

    state_abbr = STATE_ABBREVIATIONS.get(state, state[:2].upper())
    
    for unmatched in unmatched_records:
        group_rows = unmatched['group_rows']
        for prepared in group_rows:
            # Rebuild PLSSID with new meridian
            plssid_new, _ = build_plss_ids(
                state_abbr, meridian,
                prepared['twp_num'],
                prepared['twp_dir'],
                prepared['rng_num'],
                prepared['rng_dir'],
                prepared['section'],
                ''
            )
            
            # Create new prepared row with new meridian PLSSID
            new_prepared = prepared.copy()
            new_prepared['plssid'] = plssid_new
            new_prepared['meridian'] = meridian
            prepared_rows.append(new_prepared)
            needed_areas.add((state_abbr, meridian, prepared['twp_num'], prepared['twp_dir'], 
                            prepared['rng_num'], prepared['rng_dir']))
    
    if not prepared_rows:
        return 0
    
    # Create PLSS subset for new meridian
    plss_subset = create_plss_subset(plss_layer, needed_areas)
    if not plss_subset:
        return 0
    
    plss_lookup, section_geoms = build_plss_index(plss_subset)

    # Build field index map once for performance (avoid repeated O(n) lookups)
    field_index_map = {f.upper(): i for i, f in enumerate(cursor_fields)}

    # Group by same key structure
    grouped_rows = defaultdict(list)
    for prepared in prepared_rows:
        group_key = (
            prepared['lease_code'],
            prepared['township'],
            prepared['range'],
            prepared['section']
        )
        grouped_rows[group_key].append(prepared)
    
    # Retry matching
    matched_count = 0
    with arcpy.da.InsertCursor(output_fc, cursor_fields) as cursor:
        for group_key, group_rows in grouped_rows.items():
            try:
                matched, row_data, _ = process_grouped_rows(
                    group_key, group_rows, plss_lookup, section_geoms,
                    process_date, stats, match_quality_counts, [],
                    cursor_fields, fs_field_to_csv_map, plss_subset
                )
                
                if matched:
                    # Update debug info to indicate meridian fallback (using pre-built index map)
                    debug_idx = field_index_map.get('DEBUG_INFO', -1)
                    if debug_idx >= 0:
                        row_data[debug_idx] = (row_data[debug_idx] or '') + f"; Meridian {meridian} fallback"

                    # Update match method (using pre-built index map)
                    method_idx = field_index_map.get('MATCH_METHOD', -1)
                    if method_idx >= 0:
                        state_prefix = state_abbr
                        row_data[method_idx] = row_data[method_idx].replace("Matched:", f"Matched ({state_prefix}{meridian}):")
                    
                    cursor.insertRow(row_data)
                    matched_count += 1
                    stats['no_match'] -= 1  # Remove from no_match count since we matched
                    
            except Exception as e:
                lease_code, township, range_val, section = group_key
                arcpy.AddWarning(f"Error processing {state}{meridian} retry for lease {lease_code}, section {section}: {str(e)}")
    
    arcpy.AddMessage(f"Matched {matched_count} additional records using {state} meridian {meridian} fallback.")
    return matched_count

def report_statistics(stats, skipped_records, match_quality_counts, failed_matches):
    """Report processing statistics."""
    arcpy.AddMessage(f"\n{'=' * 80}")
    arcpy.AddMessage(f"Total rows: {stats['total']}")
    arcpy.AddMessage(f"Skipped: {stats['skipped']}")
    arcpy.AddMessage(f"Exact matches: {stats['exact_match']}")
    arcpy.AddMessage(f"Parent matches: {stats['parent_match']}")
    arcpy.AddMessage(f"Section fallbacks: {stats['section_fallback']}")
    arcpy.AddMessage(f"Lot-based matches: {stats.get('lot_match', 0)}")
    arcpy.AddMessage(f"No matches: {stats['no_match']}")
    arcpy.AddMessage(f"Errors: {stats['errors']}")
    total_matched = stats['exact_match'] + stats['parent_match'] + stats['section_fallback']
    arcpy.AddMessage(f"Total matched: {total_matched}")
    
    # Detailed skip reporting
    if stats['skipped'] > 0:
        arcpy.AddMessage(f"\n{'=' * 80}")
        arcpy.AddMessage(f"SKIPPED RECORDS")
        
        skip_reasons = {
            'duplicate': 'Exact duplicate rows',
            'missing_section_or_state': 'Missing Section or State',
            'existing_lease_code': 'Lease Code already exists (APPEND mode)',
            'unsupported_state': 'Unsupported State (not in MERIDIAN_MAP)',
            'invalid_township_range': 'Invalid Township/Range (cannot parse)'
        }
        
        for reason_key, reason_label in skip_reasons.items():
            count = skipped_records[reason_key]['count']
            if count > 0:
                arcpy.AddMessage(f"\n{reason_label}: {count}")
                examples = skipped_records[reason_key]['examples']
                if examples:
                    arcpy.AddMessage(f"  All skipped records ({len(examples)} total):")
                    for i, example in enumerate(examples, 1):
                        if reason_key:
                            arcpy.AddMessage(f"    {i}. Lease: {example.get('lease_code', 'N/A')}, "
                                           f"Tract: {example.get('tract_code', 'N/A')}, "
                                           f"Sec: {example.get('section', 'N/A')}, "
                                           f"T{example.get('township', 'N/A')}, "
                                           f"R{example.get('range', 'N/A')}")
        
        # Verify total
        total_tracked_skips = sum(skipped_records[r]['count'] for r in skipped_records)
        if total_tracked_skips != stats['skipped']:
            arcpy.AddWarning(f"\nNote: Total tracked skips ({total_tracked_skips}) does not match "
                            f"total skipped count ({stats['skipped']}). There may be additional skip reasons.")
    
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

# ============================================================================
# Main Execution
# ============================================================================

def main(csv_path=None, output_fc=None, append_mode="TRUNCATE_APPEND"):
    """Main function to process PLSS data from CSV and append to feature service."""
    # Get parameters
    if csv_path is None:
        try:
            csv_path = arcpy.GetParameterAsText(0)
        except:
            csv_path = None
            
    if output_fc is None:
        try: 
            output_fc = arcpy.GetParameterAsText(1)
        except:
            output_fc = None
    if append_mode is None:
        try:
            arcpy.GetParameterAsText(2)
        except:
            append_mode = "TRUNCATE_APPEND"

    arcpy.env.overwriteOutput = True

    # Log PLSS layer configuration
    arcpy.AddMessage(f"PLSS layers configured:")
    arcpy.AddMessage(f"  Wyoming: {PLSS_LAYERS['WYOMING']}")
    arcpy.AddMessage(f"  Colorado: {PLSS_LAYERS['COLORADO']}")

    # Read CSV header
    csv_columns = read_csv_columns(csv_path)
    arcpy.AddMessage(f"Found {len(csv_columns)} columns in CSV: {', '.join(csv_columns[:10])}...")

    # Setup output feature class
    # Note: plss_layer needs to be defined - using first available PLSS layer
    first_plss_layer = list(PLSS_LAYERS.values())[0] if PLSS_LAYERS else None
    output_fc, is_feature_service, output_exists = setup_output_feature_class(output_fc, append_mode, first_plss_layer)

    # Add fields to output
    add_fields_to_output(output_fc, csv_columns, is_feature_service, output_exists)

    # Get existing lease codes
    existing_lease_codes = get_existing_lease_codes(output_fc, append_mode)

    # Initialize statistics
    process_date = datetime.datetime.now()
    stats = {
        'total': 0,
        'skipped': 0,
        'exact_match': 0,
        'parent_match': 0,
        'section_fallback': 0,
        'no_match': 0,
        'errors': 0,
        'ALL_match': 0,
        'lot_match': 0
    }
    failed_matches = []
    match_quality_counts = {}
    skipped_records = {
        'duplicate': {'count': 0, 'examples': []},
        'missing_section_or_state': {'count': 0, 'examples': []},
        'existing_lease_code': {'count': 0, 'examples': []},
        'unsupported_state': {'count': 0, 'examples': []},
        'invalid_township_range': {'count': 0, 'examples': []}
    }

    arcpy.AddMessage(f"\nProcessing CSV: {csv_path}")
    arcpy.AddMessage("=" * 80)

    # Read and prepare CSV rows
    prepared_rows, needed_areas = read_and_prepare_csv_rows(
        csv_path, MERIDIAN_MAP, existing_lease_codes, append_mode, stats, skipped_records
    )

    if not prepared_rows:
        arcpy.AddWarning("No rows remained after pre-filtering input data.")
    else:
        # Group prepared rows by state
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

        # Build field mappings
        cursor_fields, csv_to_fs_field_map, fs_field_to_csv_map = build_field_mappings(output_fc, csv_columns)
        arcpy.AddMessage(f"Using {len(cursor_fields)} fields in output: {', '.join(cursor_fields[:10])}...")
        if csv_to_fs_field_map:
            arcpy.AddMessage(f"Field mapping: {len(csv_to_fs_field_map)} CSV columns mapped to feature service fields")

        # Track unmatched records by state for meridian fallbacks
        unmatched_wyoming_records = []
        unmatched_colorado_records = []

        # Process all states with a single cursor (like plss_test.py for better performance)
        with arcpy.da.InsertCursor(output_fc, cursor_fields) as cursor:
            # Process each state separately but within the same cursor
            for state, state_rows in rows_by_state.items():
                unmatched_records = process_state_rows_with_cursor(
                    state, state_rows, PLSS_LAYERS.get(state), needed_areas_by_state,
                    process_date, stats, match_quality_counts, failed_matches,
                    cursor_fields, fs_field_to_csv_map, cursor
                )

                # Store unmatched records for retry
                if state == 'WYOMING':
                    unmatched_wyoming_records.extend(unmatched_records)
                elif state == 'COLORADO':
                    unmatched_colorado_records.extend(unmatched_records)

        # Retry unmatched Wyoming records with meridian 34
        if unmatched_wyoming_records:
            wy_plss_layer = PLSS_LAYERS.get('WYOMING')
            if wy_plss_layer:
                retry_unmatched_with_meridian(
                    unmatched_wyoming_records, 'WYOMING', '34', wy_plss_layer,
                    process_date, stats, match_quality_counts,
                    cursor_fields, fs_field_to_csv_map, output_fc
                )

        # Retry unmatched Colorado records with meridians 23 and 31
        if unmatched_colorado_records:
            co_plss_layer = PLSS_LAYERS.get('COLORADO')
            if co_plss_layer:
                # Try meridian 23 first, then 31
                for co_meridian in ['23', '31']:
                    if not unmatched_colorado_records:
                        break  # All records matched
                    # Retry all unmatched records with this meridian
                    retry_unmatched_with_meridian(
                        unmatched_colorado_records, 'COLORADO', co_meridian, co_plss_layer,
                        process_date, stats, match_quality_counts,
                        cursor_fields, fs_field_to_csv_map, output_fc
                    )
                    # Note: The retry function handles matching internally
                    # For simplicity, we try both meridians on all unmatched records

    # Report final statistics
    report_statistics(stats, skipped_records, match_quality_counts, failed_matches)


if __name__ == "__main__":
    main()

# Current as of 12/3/2025
# AI Refactoring Phase 1 & Phase 2 12/9/2025 (Added additional error handling, fixed magic numbers, split functions)