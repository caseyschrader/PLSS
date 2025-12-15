# excalibur_workflow_toolbox.py
"""
Excalibur Workflow Toolbox
Processes Excalibur Excel workbook through CSV conversion, PLSS mapping, and overlap analysis
"""

import arcpy
import os
import sys
import pandas as pd
from datetime import datetime


class Toolbox(object):
    def __init__(self):
        """Define the toolbox properties"""
        self.label = "Excalibur Workflow Toolbox"
        self.alias = "excalibur"
        self.tools = [ExcaliburWorkflowTool]


class ExcaliburWorkflowTool(object):
    def __init__(self):
        """Define the tool properties"""
        self.label = "Run Excalibur Workflow"
        self.description = ("Processes Excalibur Excel workbook through CSV conversion, "
                           "PLSS mapping, and overlap analysis")
        self.canRunInBackground = False

    def getParameterInfo(self):
        """Define parameter definitions"""
        
        # Parameter 0: Input Excel File
        param0 = arcpy.Parameter(
            displayName="Input Excalibur Excel Workbook",
            name="excel_file",
            datatype="DEFile",
            parameterType="Required",
            direction="Input")
        param0.filter.list = ['xlsx', 'xls']
        
        # Parameter 1: Working Directory
        param1 = arcpy.Parameter(
            displayName="Working Directory (for CSV output)",
            name="working_dir",
            datatype="DEFolder",
            parameterType="Required",
            direction="Input")
        param1.value = os.path.dirname(os.path.realpath(__file__))
        
        # Parameter 2: Leasehold Feature Service URL
        param2 = arcpy.Parameter(
            displayName="Leasehold Feature Service URL",
            name="leasehold_service",
            datatype="GPString",
            parameterType="Required",
            direction="Input")
        param2.value = "https://gisgateway.williams.com/arcgis/rest/services/Hosted/ExcaliburToPLSS/FeatureServer/0"
        
        # Parameter 3: Surface Feature Service URL
        param3 = arcpy.Parameter(
            displayName="Surface Feature Service URL",
            name="surface_service",
            datatype="GPString",
            parameterType="Required",
            direction="Input")
        param3.value = "https://gisgateway.williams.com/arcgis/rest/services/Hosted/ExcaliburSurface/FeatureServer/0"
        
        # Parameter 4: Right of Way Feature Service URL
        param4 = arcpy.Parameter(
            displayName="Right of Way Feature Service URL",
            name="row_service",
            datatype="GPString",
            parameterType="Required",
            direction="Input")
        param4.value = "https://gisgateway.williams.com/arcgis/rest/services/Hosted/ExcaliburROW/FeatureServer/0"
        
        # Parameter 5: PLSS Mapper Script
        param5 = arcpy.Parameter(
            displayName="PLSS Mapper Script Path",
            name="plss_mapper",
            datatype="DEFile",
            parameterType="Required",
            direction="Input")
        param5.filter.list = ['py']
        param5.value = os.path.join(os.path.dirname(os.path.realpath(__file__)), "plss_mapper.py")

        # Parameter 6: Overlap Mapper Script
        param6 = arcpy.Parameter(
            displayName="Overlap Mapper Script Path",
            name="overlap_mapper",
            datatype="DEFile",
            parameterType="Required",
            direction="Input")
        param6.filter.list = ['py']
        param6.value = os.path.join(os.path.dirname(os.path.realpath(__file__)), "overlap_mapper.py")
        
        # Parameter 7: Overlap Output
        param7 = arcpy.Parameter(
            displayName="Overlap Feature Service URL",
            name="overlap_service",
            datatype="GPString",
            parameterType="Required",
            direction="Input")
        param7.value = "https://gisgateway.williams.com/arcgis/rest/services/Hosted/ExcaliburOverlaps/FeatureServer/0"
        
        params = [param0, param1, param2, param3, param4, param5, param6, param7]
        return params

    def isLicensed(self):
        """Set whether tool is licensed to execute."""
        return True

    def updateParameters(self, parameters):
        """Modify the values and properties of parameters before internal
        validation is performed."""
        return

    def updateMessages(self, parameters):
        """Modify the messages created by internal validation for each tool
        parameter."""
        return

    def execute(self, parameters, messages):
        """The source code of the tool."""
        
        # Get parameters
        excel_file = parameters[0].valueAsText
        working_dir = parameters[1].valueAsText
        leasehold_service = parameters[2].valueAsText
        surface_service = parameters[3].valueAsText
        row_service = parameters[4].valueAsText
        plss_mapper_script = parameters[5].valueAsText
        overlap_mapper_script = parameters[6].valueAsText
        overlap_service = parameters[7].valueAsText
        
        arcpy.AddMessage("=" * 80)
        arcpy.AddMessage("EXCALIBUR WORKFLOW TOOL")
        arcpy.AddMessage("=" * 80)
        arcpy.AddMessage(f"Started: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
        arcpy.AddMessage("")
        
        try:
            # =====================================================================
            # STEP 1: Excel to CSV Conversion
            # =====================================================================
            arcpy.AddMessage("STEP 1: Converting Excel workbook to CSVs")
            arcpy.AddMessage("-" * 80)
            
            leasehold_csv = os.path.join(working_dir, "leasehold.csv")
            surface_csv = os.path.join(working_dir, "surface.csv")
            row_csv = os.path.join(working_dir, "row.csv")
            
            self.excel_to_csvs(excel_file, leasehold_csv, surface_csv, row_csv)
            
            arcpy.AddMessage(f"Created: {leasehold_csv}")
            arcpy.AddMessage(f"Created: {surface_csv}")
            arcpy.AddMessage(f"Created: {row_csv}")
            arcpy.AddMessage("")
            
            # =====================================================================
            # STEP 2: Run PLSS Mapper for Leasehold
            # =====================================================================
            arcpy.AddMessage("STEP 2: Mapping Leasehold data to PLSS")
            arcpy.AddMessage("-" * 80)
            
            self.run_plss_mapper(
                plss_mapper_script,
                leasehold_csv,
                leasehold_service,
                "Leasehold"
            )
            
            arcpy.AddMessage("")
            
            # =====================================================================
            # STEP 3: Run PLSS Mapper for Surface
            # =====================================================================
            arcpy.AddMessage("STEP 3: Mapping Surface data to PLSS")
            arcpy.AddMessage("-" * 80)
            
            self.run_plss_mapper(
                plss_mapper_script,
                surface_csv,
                surface_service,
                "Surface"
            )
            
            arcpy.AddMessage("")
            
            # =====================================================================
            # STEP 4: Run PLSS Mapper for Right of Way
            # =====================================================================
            arcpy.AddMessage("STEP 4: Mapping Right of Way data to PLSS")
            arcpy.AddMessage("-" * 80)
            
            self.run_plss_mapper(
                plss_mapper_script,
                row_csv,
                row_service,
                "Right of Way"
            )
            
            arcpy.AddMessage("")
    
            
            # =====================================================================
            # STEP 6: Run Overlap Analysis
            # =====================================================================
            arcpy.AddMessage("STEP 6: Running overlap analysis")
            arcpy.AddMessage("-" * 80)
            
            self.run_overlap_mapper(
                overlap_mapper_script,
                leasehold_service,
                overlap_service
            )
            
            arcpy.AddMessage("")
            
            # =====================================================================
            # COMPLETION
            # =====================================================================
            arcpy.AddMessage("=" * 80)
            arcpy.AddMessage("WORKFLOW COMPLETED SUCCESSFULLY")
            arcpy.AddMessage("=" * 80)
            arcpy.AddMessage(f"Completed: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
            arcpy.AddMessage("")
            arcpy.AddMessage("Output Feature Services:")
            arcpy.AddMessage(f"  - Leasehold: {leasehold_service}")
            arcpy.AddMessage(f"  - Surface: {surface_service}")
            arcpy.AddMessage(f"  - Right of Way: {row_service}")
            arcpy.AddMessage(f"  - Overlaps: {overlap_service}")
            
        except Exception as e:
            arcpy.AddError(f"Workflow failed: {str(e)}")
            arcpy.AddError(f"Error type: {type(e).__name__}")
            import traceback
            arcpy.AddError(traceback.format_exc())
            raise
        
        return

    def excel_to_csvs(self, excel_file, leasehold_csv, surface_csv, row_csv):
        """Convert Excel workbook to CSV files"""
        arcpy.AddMessage("Reading Excel workbook...")
        
        # Import the Excalibur Workbook and separate into individual sheets
        leasehold_df = pd.read_excel(excel_file, sheet_name="Lse+Min_ACTIVE", header=1)
        surface_df = pd.read_excel(excel_file, sheet_name="Non-Lse+Min_ALL", header=1)
        
        arcpy.AddMessage(f"Leasehold records: {len(leasehold_df)}")
        arcpy.AddMessage(f"Surface records: {len(surface_df)}")
        
        # Converting to dataframe set the Tract_Section column to floats, but we want integers
        leasehold_df['Tract_Section'] = leasehold_df['Tract_Section'].astype('Int64')
        surface_df['Tract_Section'] = surface_df['Tract_Section'].astype('Int64')
        
        # Converting dates to datetime data types
        dt_cols = ['Lease_Date', 'Lease_EffDate', 'Lease_ExpDate']
        
        leasehold_df[dt_cols] = leasehold_df[dt_cols].apply(
            lambda s: pd.to_datetime(s, errors='coerce').dt.date
        )
        surface_df[dt_cols] = leasehold_df[dt_cols].apply(
            lambda s: pd.to_datetime(s, errors='coerce').dt.date
        )
        
        # Create a separate dataframe of Right of Way records in the surface_df
        row_df = surface_df[surface_df['Lease_Type'].str.contains(
            r'\bRIGHT OF WAY\b|\bROW\b|\bEASEMENT\b', 
            case=False, 
            na=False
        )]
        
        surface_df = surface_df[~surface_df['Lease_Type'].str.contains(
            r'\bRIGHT OF WAY\b|\bROW\b|\bEASEMENT\b',
            case=False,
            na=False)]
        
        arcpy.AddMessage(f"Right of Way records: {len(row_df)}")
        
        # Export CSVs (without headers as per original script)
        leasehold_df.to_csv(leasehold_csv, index=False)
        surface_df.to_csv(surface_csv, index=False)
        row_df.to_csv(row_csv, index=False)
        
        arcpy.AddMessage("CSV export completed")

    def run_plss_mapper(self, script_path, csv_path, output_service, dataset_name):
        """Run the PLSS mapper script"""
        arcpy.AddMessage(f"Processing {dataset_name} data...")
        arcpy.AddMessage(f"Input CSV: {csv_path}")
        arcpy.AddMessage(f"Output Service: {output_service}")
        
        # Import and run the PLSS mapper script
        # Add script directory to path so imports work
        script_dir = os.path.dirname(script_path)
        if script_dir not in sys.path:
            sys.path.insert(0, script_dir)
        
        # Import the module
        import importlib.util
        spec = importlib.util.spec_from_file_location("plss_mapper", script_path)
        plss_mapper = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(plss_mapper)
        
        # Call the main function with parameters
        # Assuming the script has a main function that accepts csv_path and output_service
        if hasattr(plss_mapper, 'main'):
            plss_mapper.main(csv_path, output_service)
        else:
            arcpy.AddWarning(f"PLSS mapper script does not have a main() function. "
                           f"Running script directly...")
            # If no main function, execute the script with environment variables
            os.environ['PLSS_INPUT_CSV'] = csv_path
            os.environ['PLSS_OUTPUT_SERVICE'] = output_service
            exec(open(script_path).read())
        
        arcpy.AddMessage(f"{dataset_name} PLSS mapping completed")

    def run_overlap_mapper(self, script_path, input_service, output_service):
        """Run the overlap mapper script"""
        arcpy.AddMessage("Running overlap analysis...")
        arcpy.AddMessage(f"Input Service: {input_service}")
        arcpy.AddMessage(f"Output Service: {output_service}")
        
        # Import and run the overlap mapper script
        script_dir = os.path.dirname(script_path)
        if script_dir not in sys.path:
            sys.path.insert(0, script_dir)
        
        # Import the module
        import importlib.util
        spec = importlib.util.spec_from_file_location("overlap_mapper", script_path)
        overlap_mapper = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(overlap_mapper)
        
        # Call the overlap finding function
        if hasattr(overlap_mapper, 'find_lease_overlaps_full_polygons'):
            overlap_mapper.find_lease_overlaps_full_polygons(
                input_service,
                output_service
            )
        else:
            arcpy.AddWarning("Overlap mapper script does not have expected function. "
                           "Running script directly...")
            os.environ['OVERLAP_INPUT_SERVICE'] = input_service
            os.environ['OVERLAP_OUTPUT_SERVICE'] = output_service
            exec(open(script_path).read())
        
        arcpy.AddMessage("Overlap analysis completed")


# For standalone testing
if __name__ == "__main__":
    # This allows the script to be run directly for testing
    arcpy.AddMessage("This is a Python Toolbox (.pyt) file.")
    arcpy.AddMessage("4. Run the 'Run Excalibur Workflow' tool")