import pandas as pd
import os

current_dir = os.getcwd()

LEASEHOLD_CSV_PATH = fr"{current_dir}\leasehold.csv"
SURFACE_CSV_PATH = fr"{current_dir}\surface.csv"
ROW_CSV_PATH = fr"{current_dir}\row.csv"

def main():

    # Import the Excalibur Workbook and seperate into individual sheets
    leasehold_df = pd.read_excel("ES_Excalibur-Agreement-Data_11-6-2025.xlsx", sheet_name="Lse+Min_ACTIVE", header=1)
    surface_df = pd.read_excel("ES_Excalibur-Agreement-Data_11-6-2025.xlsx", sheet_name="Non-Lse+Min_ALL", header=1)

    # Converting to dataframe set the Tract_Section column to floats, but we want it to be integers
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

    # Create a seperate dataframe of Right of Way records in the surface_df
    row_df = surface_df[surface_df['Lease_Type'].str.contains(r'\bRIGHT OF WAY\b|\bROW\b|\bEASEMENT\b', case=False, na=False)]
    surface_df = surface_df[~surface_df['Lease_Type'].str.contains(r'\bRIGHT OF WAY\b|\bROW\b|\bEASEMENT\b', case=False, na=False)]


    # Export csvs
    return leasehold_df.to_csv(LEASEHOLD_CSV_PATH, index=False), surface_df.to_csv(SURFACE_CSV_PATH, index=False), row_df.to_csv(ROW_CSV_PATH, index=False)

if __name__ == "__main__":
    main()