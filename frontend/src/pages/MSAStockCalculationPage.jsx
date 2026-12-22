import React, { useState, useEffect, useRef } from 'react';
import { Calculator, Filter, Calendar, Save, Plus, Trash2, Download, X, ChevronDown, CheckCircle2, AlertTriangle, Warehouse, RefreshCw } from 'lucide-react';
import { msaAPI } from '../services/api';
import { fmtDateTime, todayIst } from '@/utils/istTime';
import toast from 'react-hot-toast';
import CascadingFilters from '../components/filters/CascadingFilters';
import ArchSourcePicker from '../components/ArchSourcePicker';
import { confirmDialog } from '../components/ui/ConfirmDialog';
import useAuthStore from '@/store/authStore';

// Page id + actions: backend app/security/access_pages/listing_alloc.py (Settings → Roles)
const MSA_PAGE = 'MSA';
const NO_RUN = 'Needs the MSA Stock Calculation › Run permission (Settings → Roles)';
const NO_EDIT = 'Needs the MSA Stock Calculation › Edit permission (Settings → Roles)';

function AddFilterColumnModal({ columns, existingFilters, onAdd, onClose }) {
  const [search, setSearch] = useState('');
  const availableColumns = columns.filter(
    c => !existingFilters.includes(c) && c.toLowerCase().includes(search.toLowerCase())
  );
  return (
    <div className="fixed inset-0 bg-black/50 flex items-center justify-center z-50" onClick={onClose}>
      <div className="bg-white rounded-xl shadow-2xl w-full max-w-md animate-fade-in" onClick={e => e.stopPropagation()}>
        <div className="card-header">
          <h3 className="font-semibold text-[13px] text-gray-900">Add Filter Column</h3>
        </div>
        <div className="p-3 border-b">
          <input
            type="text"
            value={search}
            onChange={e => setSearch(e.target.value)}
            placeholder="Search columns..."
            className="input"
            autoFocus
          />
        </div>
        <div className="max-h-64 overflow-y-auto">
          {availableColumns.length === 0 ? (
            <div className="p-6 text-center text-gray-400 text-[11px]">No more columns available</div>
          ) : (
            availableColumns.map(col => (
              <button
                key={col}
                onClick={() => { onAdd(col); onClose(); }}
                className="w-full text-left px-4 py-2.5 text-[11px] hover:bg-primary-50 flex items-center justify-between transition-colors"
              >
                <span>{col}</span>
              </button>
            ))
          )}
        </div>
        <div className="p-3 border-t bg-gray-50">
          <button onClick={onClose} className="btn-secondary btn-sm w-full">Cancel</button>
        </div>
      </div>
    </div>
  );
}

export default function MSAStockCalculationPage() {
  const can = useAuthStore(s => s.can);
  const canRun = can(MSA_PAGE, 'RUN');
  const canEdit = can(MSA_PAGE, 'EDIT');
  const canExport = can(MSA_PAGE, 'EXPORT');   // the CSV files built from the results below
  // Back-dated run (Super Admin only): ET_MSA_STK read from an ET_MSA_STK__ARCH copy.
  // '' = live. Never saved — a reload is live again. The API refuses everyone else.
  const isSuperAdmin = useAuthStore(s => (s.roles || []).includes('SUPER_ADMIN'));
  const [archDate, setArchDate] = useState('');
  const [archCopy, setArchCopy] = useState(null);
  const liveDateRef = useRef('');               // the live date picked on open, to go back to
  const [date, setDate] = useState('');
  const [rdc, setRdc] = useState('');
  const [sloc, setSloc] = useState('');
  const [table, setTable] = useState('');
  const [tableList, setTableList] = useState([]);
  const [filterColumns, setFilterColumns] = useState([]);
  const [filters, setFilters] = useState({});
  const [loading, setLoading] = useState(false);
  const [token, setToken] = useState('');
  const [saveStatus, setSaveStatus] = useState('');
  const [showAddColumnModal, setShowAddColumnModal] = useState(false);
  const [allAvailableColumns, setAllAvailableColumns] = useState([]);
  const [availableDates, setAvailableDates] = useState([]);
  const [dataDate, setDataDate] = useState(null);
  const [distinctValues, setDistinctValues] = useState({});
  // Per-column fetch state for non-cascading filters. Lets the UI tell
  // "still fetching" from "fetched but the date has no rows" — without
  // this an empty array silently rendered as "Loading values…" forever
  // (the SEG bug observed on 2026-06-11).
  const [loadingValues, setLoadingValues] = useState({});
  const [presetName, setPresetName] = useState('msa_filter');
  const [savedPresets, setSavedPresets] = useState({});
  const [selectedPreset, setSelectedPreset] = useState('msa_filter');
  const [calculationResults, setCalculationResults] = useState(null);
  const [expandResults, setExpandResults] = useState(false);
  const [sequenceId, setSequenceId] = useState(null);
  const [sequencesList, setSequencesList] = useState([]);
  const [storageJob, setStorageJob] = useState(null); // Background job info
  
  const [cascadingFilterSelection, setCascadingFilterSelection] = useState({});
  const [autoStoreResults, setAutoStoreResults] = useState(true); // Auto-store checkbox
  const [missingRdcs, setMissingRdcs] = useState([]); // RDCs with no data for chosen SLOCs

  // Warehouse SLOC pool management (ARS_MSA_SLOC_SETTINGS — Fresh/GRT)
  const [slocSettings, setSlocSettings] = useState([]);
  const [slocDirty, setSlocDirty] = useState({});        // {sloc: true} — edited but unsaved
  const [showSlocPanel, setShowSlocPanel] = useState(false);
  const [slocPanelBusy, setSlocPanelBusy] = useState(false);
  
  // Ref to track if initialization is complete (prevents auto-load on mount)
  const isInitializedRef = useRef(false);
  
  // Define cascading hierarchy column names
  const cascadingColumnHierarchy = ['ST_CD', 'SLOC', 'DIV'];
  
  // Check if any cascading columns are selected
  const hasCascadingColumns = filterColumns && filterColumns.some(col => 
    cascadingColumnHierarchy.includes(col)
  );
  
  // Get only cascading columns that are selected
  const selectedCascadingColumns = filterColumns?.filter(col => 
    cascadingColumnHierarchy.includes(col)
  ) || [];
  
  // Get non-cascading columns (any column NOT in the cascade hierarchy)
  const nonCascadingColumns = filterColumns?.filter(col => 
    !cascadingColumnHierarchy.includes(col)
  ) || [];
  
  // Build cascading filter hierarchy for selected columns
  const activeCascadingHierarchy = cascadingColumnHierarchy
    .filter(col => selectedCascadingColumns.includes(col))
    .map(col => {
      // ST_CD of the MSA stock is the warehouse the pieces lie in, not a store
      const labels = { ST_CD: 'Warehouse (RDC)', SLOC: 'Storage Location (SLOC)', DIV: 'Division' };
      return { name: col, label: labels[col] };
    });

  // Helper function to download JSON as CSV
  const downloadCSV = (data, filename) => {
    if (!canExport || !data || data.length === 0) return;
    const columns = Object.keys(data[0]);
    const csvRows = [
      columns.join(','),
      ...data.map(row => columns.map(col => `"${String(row[col] ?? '').replace(/"/g, '""')}"`).join(','))
    ].join('\n');
    const blob = new Blob([csvRows], { type: 'text/csv;charset=utf-8;' });
    const link = document.createElement('a');
    if (link.download !== undefined) {
      const url = URL.createObjectURL(blob);
      link.setAttribute('href', url);
      link.setAttribute('download', filename);
      link.style.visibility = 'hidden';
      document.body.appendChild(link);
      link.click();
      document.body.removeChild(link);
    }
  };

  // Helper function to export all calculation results
  const exportAllResults = () => {
    if (!calculationResults) {
      toast.error('No calculation results found. Please run calculation first.');
      return;
    }
    
    // Export each table
    if (calculationResults.msa) downloadCSV(calculationResults.msa, `ARS_MSA_TOTAL_${date}.csv`);
    if (calculationResults.msa_gen_clr) downloadCSV(calculationResults.msa_gen_clr, `ARS_MSA_GEN_ART_${date}.csv`);
    if (calculationResults.msa_gen_clr_var) downloadCSV(calculationResults.msa_gen_clr_var, `ARS_MSA_VAR_ART_${date}.csv`);
  };

  // Export specific table by container ID
  const exportIndividualTable = (containerId) => {
    if (!calculationResults) return;
    
    let tableData = [];
    let fileName = 'export.csv';
    
    if (containerId === 'msa-results') {
      tableData = calculationResults.msa;
      fileName = `ARS_MSA_TOTAL_${date}.csv`;
    } else if (containerId === 'gen-clr-results') {
      tableData = calculationResults.msa_gen_clr;
      fileName = `ARS_MSA_GEN_ART_${date}.csv`;
    } else if (containerId === 'variants-results') {
      tableData = calculationResults.msa_gen_clr_var;
      fileName = `ARS_MSA_VAR_ART_${date}.csv`;
    }
    
    downloadCSV(tableData, fileName);
  };

  // Attach export function to window so it can be called from dynamic HTML
  useEffect(() => {
    window.exportIndividualTable = exportIndividualTable;
    return () => {
      delete window.exportIndividualTable;
    };
  }, [calculationResults, date]);

  // Populate tables when calculation results are available and drawer is expanded
  useEffect(() => {
    if (calculationResults && expandResults) {
      console.log('📊 Populating tables now that they are in DOM...');
      // Use setTimeout to ensure DOM is fully updated
      setTimeout(() => {
        displayTable('msa-results', calculationResults.msa, 'MSA Total (ARS_MSA_TOTAL)');
        displayTable('gen-clr-results', calculationResults.msa_gen_clr, 'Generated Articles (ARS_MSA_GEN_ART)');
        displayTable('variants-results', calculationResults.msa_gen_clr_var, 'Variant Articles (ARS_MSA_VAR_ART)');
      }, 0);
    }
  }, [calculationResults, expandResults]);

  // ---- Warehouse SLOC pool (Fresh/GRT) handlers ----
  const loadSlocSettings = () => {
    return msaAPI.slocSettings()
      .then(res => {
        setSlocSettings(res.data?.data?.settings || []);
        setSlocDirty({});
      })
      .catch(err => console.warn('Could not load SLOC pool settings:', err));
  };

  const handleSlocFieldChange = (sloc, patch) => {
    setSlocSettings(prev => prev.map(s => (s.sloc === sloc ? { ...s, ...patch } : s)));
    setSlocDirty(prev => ({ ...prev, [sloc]: true }));
  };

  const handleSaveSlocSettings = () => {
    const dirtyRows = slocSettings
      .filter(s => slocDirty[s.sloc])
      .map(s => ({ sloc: s.sloc, sloc_type: s.sloc_type, is_active: s.is_active }));
    if (dirtyRows.length === 0) {
      toast('No pool changes to save');
      return;
    }
    setSlocPanelBusy(true);
    msaAPI.bulkSlocSettings(dirtyRows)
      .then(res => {
        toast.success(res.data?.message || `Saved ${dirtyRows.length} SLOC pool change(s)`);
        return loadSlocSettings();
      })
      .catch(err => toast.error(`Error saving pools: ${err.response?.data?.detail || err.message}`))
      .finally(() => setSlocPanelBusy(false));
  };

  const handleSyncSlocSettings = () => {
    setSlocPanelBusy(true);
    msaAPI.syncSlocSettings()
      .then(res => {
        toast.success(res.data?.message || 'SLOC pools synced');
        return loadSlocSettings();
      })
      .catch(err => toast.error(`Error syncing: ${err.response?.data?.detail || err.message}`))
      .finally(() => setSlocPanelBusy(false));
  };

  // Initialize: Load columns and dates from MSA view + Load presets from localStorage
  useEffect(() => {
    console.log('🚀 Initializing MSA page...');

    // Load stored sequences on page open (previously only loaded after a
    // calc succeeded, so the panel showed "No stored sequences yet" even
    // when sequences existed).
    msaAPI.getStoredSequences(10)
      .then(seqRes => setSequencesList(seqRes.data?.data?.sequences || []))
      .catch(err => console.warn('Could not load sequences list:', err));

    // Load warehouse SLOC pool settings (Fresh/GRT panel)
    loadSlocSettings();

    // Load filter configs from API
    msaAPI.getColumns()
      .then(res => {
        console.log('✅ Full API Response:', res);
        
        // Extract data from nested response structure
        let datesList = [];
        let columnsList = [];
        let configsList = [];
        
        if (res.data && res.data.data) {
          datesList = res.data.data.dates || [];
          columnsList = res.data.data.columns || [];
          configsList = res.data.data.filter_configs || [];
          if (res.data.data.data_date) setDataDate(res.data.data.data_date);
        } else if (res.data) {
          console.warn('⚠️ Unexpected response structure:', res.data);
        }
        
        console.log('📅 Dates from API:', datesList);
        console.log('📊 Columns from API:', columnsList);
        console.log('📋 Filter Configs from API:', configsList);
        
        // Load filter configs from API
        if (configsList && configsList.length > 0) {
          const presetsObj = {};
          configsList.forEach(config => {
            presetsObj[config.name] = {
              id: config.id,
              name: config.name,
              created_at: config.created_at
            };
          });
          setSavedPresets(presetsObj);
          console.log('✅ Loaded filter configs:', Object.keys(presetsObj));
          
          // Auto-select first config
          if (configsList.length > 0) {
            setSelectedPreset(configsList[0].name);
            console.log('🎯 Auto-selected first config:', configsList[0].name);
          }
        }
        
        // Set columns
        if (columnsList.length > 0) {
          setAllAvailableColumns(columnsList);
          console.log('✅ Set columns:', columnsList.length);
        } else {
          console.warn('⚠️ No columns returned');
        }
        
        // Set dates and auto-select previous day (yesterday)
        if (datesList.length > 0) {
          setAvailableDates(datesList);
          // Calculate yesterday (previous day, IST)
          const yesterday = todayIst(Date.now() - 86400000);
          
          // Check if yesterday exists in the dates list, if not use first available date
          const selectedDate = datesList.includes(yesterday) ? yesterday : datesList[0];
          liveDateRef.current = selectedDate;
          setDate(selectedDate);
          console.log(`✅ Set dates (${datesList.length}), auto-selected yesterday:`, selectedDate);
        } else {
          console.warn('⚠️ No dates returned, using fallback');
          // Fallback: use yesterday's date (previous day, IST)
          const yesterday = todayIst(Date.now() - 86400000);
          setAvailableDates([yesterday]);
          setDate(yesterday);
          console.log('📅 Using fallback date (yesterday):', yesterday);
        }
      })
      .catch(err => {
        console.error('❌ Error loading MSA columns:', err);
        console.error('Error details:', err.response?.data || err.message);
        
        // Fallback behavior: use yesterday (previous day)
        const fallbackDate = todayIst(Date.now() - 86400000);
        setAvailableDates([fallbackDate]);
        setDate(fallbackDate);
        
        // Try to show error to user
        console.warn('⚠️ Using fallback date due to API error');
        
        // Mark initialization as complete
        isInitializedRef.current = true;
        console.log('✅ Initialization complete, will now auto-load presets');
      })
      .then(() => {
        // Mark initialization as complete (success path)
        if (!isInitializedRef.current) {
          isInitializedRef.current = true;
          console.log('✅ Initialization complete (success), will now auto-load presets');
        }
      });
  }, []);

  // Handle filter column selection
  const handleFilterChange = (col, value) => {
    setFilters(f => {
      const current = f[col] || [];
      if (!Array.isArray(current)) {
        return { ...f, [col]: [value] };
      }
      // Toggle: add if not present, remove if present
      if (current.includes(value)) {
        return { ...f, [col]: current.filter(v => v !== value) };
      } else {
        return { ...f, [col]: [...current, value] };
      }
    });
  };

  // Toggle filter value (for tags)
  const handleToggleFilterValue = (col, value) => {
    handleFilterChange(col, value);
  };

  // Handle cascading filter changes
  const handleCascadingFilterSelectionChange = (updatedSelection) => {
    console.log('🔗 Cascading filter selection changed:', updatedSelection);
    setCascadingFilterSelection(updatedSelection);
    
    // Merge cascading filters into the main filter state
    const mergedFilters = { ...filters };
    
    // Add cascading filter selections
    Object.entries(updatedSelection).forEach(([col, values]) => {
      if (values && values.length > 0) {
        mergedFilters[col] = values;
      } else {
        // Remove if empty
        delete mergedFilters[col];
      }
    });
    
    setFilters(mergedFilters);
    console.log('📦 Merged filters:', mergedFilters);
  };

  // Save filter preset
  const handleSavePreset = () => {
    if (!presetName.trim()) {
      toast.error('Please enter a preset name');
      return;
    }
    
    console.log(`💾 Saving preset to backend: ${presetName}`);
    setLoading(true);
    
    const threshold = parseInt(document.getElementById('msa-threshold')?.value || 25);
    
    // Call backend to save config
    msaAPI.saveConfig({
      name: presetName,
      filter_columns: filterColumns,
      filters: filters,
      sql_agg: threshold
    })
      .then(res => {
        console.log(`✅ Saved config to backend:`, res.data.data);
        
        // Update local presets list
        const updatedPresets = { 
          ...savedPresets, 
          [presetName]: {
            id: res.data.data.id || Math.random(),
            name: presetName,
            filter_columns: filterColumns,
            filters: filters,
            created_at: new Date().toISOString()
          }
        };
        setSavedPresets(updatedPresets);
        
        // Auto-select the newly saved preset
        setSelectedPreset(presetName);
        
        console.log(`📦 All presets now:`, Object.keys(updatedPresets));
        toast.success(`Preset "${presetName}" saved successfully`);
        setLoading(false);
      })
      .catch(err => {
        console.error(`❌ Error saving preset "${presetName}":`, err);
        setLoading(false);
        toast.error(`Error saving preset: ${err.response?.data?.detail || err.message}`);
      });
  };

  // Auto-load preset when selectedPreset changes after initialization is complete
  useEffect(() => {
    // Only auto-load if:
    // 1. Initialization is complete (isInitializedRef.current = true)
    // 2. selectedPreset is set
    // 3. savedPresets are loaded  
    if (isInitializedRef.current && selectedPreset && Object.keys(savedPresets).length > 0) {
      console.log(`🔄 Auto-loading preset: "${selectedPreset}"`);
      handleLoadPreset();
    }
  }, [selectedPreset]); // Only run when selectedPreset changes

  // Load filter preset from backend data
  const handleLoadPreset = () => {
    if (!selectedPreset || !savedPresets[selectedPreset]) {
      toast.error('Please select a valid preset');
      return;
    }
    
    console.log(`📂 Loading preset from backend: ${selectedPreset}`);
    setLoading(true);
    
    // Call backend to get full config
    msaAPI.loadConfig(selectedPreset)
      .then(res => {
        const configData = res.data.data;
        
        console.log(`✅ Loaded from backend:`, configData);
        console.log(`   filter_columns: ${JSON.stringify(configData.filter_columns)}`);
        console.log(`   filters: ${JSON.stringify(configData.filters)}`);
        
        // Store loaded config in a temporary variable to check later
        const loadedColumns = configData.filter_columns || [];
        const loadedFilters = configData.filters || {};
        const cascadingColumnHierarchy = ['ST_CD', 'SLOC', 'DIV'];
        
        // Separate cascading and normal filters
        const loadedCascadingSelection = {};
        const loadedNormalFilters = {};
        
        Object.entries(loadedFilters).forEach(([col, values]) => {
          if (cascadingColumnHierarchy.includes(col)) {
            loadedCascadingSelection[col] = values || [];
          } else {
            loadedNormalFilters[col] = values || [];
          }
        });
        
        console.log(`🔗 Cascading selections:`, loadedCascadingSelection);
        console.log(`📝 Normal filters:`, loadedNormalFilters);
        
        // Update state - restore both cascading and normal filters
        setFilterColumns(loadedColumns);
        setFilters(loadedFilters); // Keep all filters for Apply Filters button
        setCascadingFilterSelection(loadedCascadingSelection); // Restore cascading state
        
        // Also update the window object for debugging
        window.__loadedPresetConfig = { 
          columns: loadedColumns, 
          filters: loadedFilters,
          cascadingSelection: loadedCascadingSelection 
        };
        console.log(`💾 Stored in window.__loadedPresetConfig`);
        
        // Fetch distinct values for each loaded column
        if (loadedColumns && Array.isArray(loadedColumns)) {
          console.log(`🔄 Fetching distinct values for ${loadedColumns.length} columns...`);
          
          setDistinctValues(prev => {
            const updated = { ...prev };
            loadedColumns.forEach(col => {
              updated[col] = []; // Initialize with empty array
            });
            return updated;
          });
          // Mark every loaded column as "loading" so the UI shows
          // "Loading values…" instead of "No values for this date" while
          // the per-column fetch promises below are in flight.
          setLoadingValues(prev => {
            const updated = { ...prev };
            loadedColumns.forEach(col => { updated[col] = true; });
            return updated;
          });
          
          // Fetch distinct values for each column
          const distinctPromises = loadedColumns.map(col =>
            // For cascading columns, pass parent filters
            (() => {
              const parentFilters = {};
              const colIndex = cascadingColumnHierarchy.indexOf(col);
              
              if (colIndex > 0 && loadedCascadingSelection) {
                for (let i = 0; i < colIndex; i++) {
                  const parentCol = cascadingColumnHierarchy[i];
                  if (loadedCascadingSelection[parentCol]?.length > 0) {
                    parentFilters[parentCol] = loadedCascadingSelection[parentCol];
                  }
                }
              }
              
              const filtersParam = Object.keys(parentFilters).length > 0 
                ? JSON.stringify(parentFilters) 
                : null;
              
              return msaAPI.getDistinct(col, date, filtersParam, archDate);
            })()
              .then(res => {
                const values = res.data?.data?.values || [];
                console.log(`  ✅ ${col}: ${values.length} values`);
                setDistinctValues(prev => ({ ...prev, [col]: values }));
              })
              .catch(err => {
                console.error(`  ❌ ${col}: Error - ${err.message}`);
                setDistinctValues(prev => ({ ...prev, [col]: [] }));
              })
              .finally(() => {
                setLoadingValues(prev => ({ ...prev, [col]: false }));
              })
          );
          
          // Wait for all distinct values to load
          Promise.all(distinctPromises).then(() => {
            console.log(`✅ All distinct values loaded!`);
          });
        }
        
        if (configData.sql_agg) {
          const thresholdInput = document.getElementById('msa-threshold');
          if (thresholdInput) {
            thresholdInput.value = configData.sql_agg;
            console.log(`⚙️ Threshold set to: ${configData.sql_agg}`);
          }
        }
        
        setLoading(false);
        
        // Verify state was updated
        setTimeout(() => {
          console.log(`✅ State verification after load:`);
          console.log(`   filterColumns: ${JSON.stringify(loadedColumns)}`);
          console.log(`   filters: ${JSON.stringify(loadedFilters)}`);
          console.log(`   cascadingFilterSelection: ${JSON.stringify(loadedCascadingSelection)}`);
          toast.success(`Preset loaded: ${loadedColumns.length} columns, ${Object.keys(loadedFilters).length} filters applied.`, { duration: 4000 });
        }, 100);
      })
      .catch(err => {
        console.error(`❌ Error loading preset:`, err);
        setLoading(false);
        toast.error(`Error: ${err.response?.data?.message || err.message}`);
      });
  };

  // Delete filter preset from backend
  const handleDeletePreset = async () => {
    if (!selectedPreset || !savedPresets[selectedPreset]) {
      toast.error('Please select a valid preset');
      return;
    }
    if (!await confirmDialog({ tone: 'danger', title: `Delete preset "${selectedPreset}"?`, confirmLabel: 'Delete preset' })) return;
    
    // TODO: Delete from backend
    const updatedPresets = { ...savedPresets };
    delete updatedPresets[selectedPreset];
    setSavedPresets(updatedPresets);
    
    setSelectedPreset('');
    console.log(`🗑️ Deleted preset: ${selectedPreset}`);
    toast.success(`Preset "${selectedPreset}" deleted`);
  };

  // Centralized distinct-value fetcher used by Add-Column, preset-load,
  // and the on-date-change refresh effect. Tracks loading state so the UI
  // can distinguish "still fetching" from "fetched but empty".
  const fetchDistinctFor = (col, forDate) => {
    setLoadingValues(prev => ({ ...prev, [col]: true }));

    const timeoutId = setTimeout(() => {
      console.warn(`⏱️ Timeout loading values for ${col}`);
      setDistinctValues(prev => ({ ...prev, [col]: [] }));
      setLoadingValues(prev => ({ ...prev, [col]: false }));
    }, 10000);

    return msaAPI.getDistinct(col, forDate, null, archDate)
      .then(res => {
        clearTimeout(timeoutId);
        const values = res.data?.data?.values || res.data?.values || [];
        console.log(`✅ Loaded ${values.length} distinct values for ${col} (date=${forDate || 'none'})`);
        setDistinctValues(prev => ({ ...prev, [col]: values }));
      })
      .catch(err => {
        clearTimeout(timeoutId);
        console.error(`❌ Error loading values for ${col}:`, err.message);
        setDistinctValues(prev => ({ ...prev, [col]: [] }));
      })
      .finally(() => {
        setLoadingValues(prev => ({ ...prev, [col]: false }));
      });
  };

  const handleAddFilterColumn = (col) => {
    if (!filterColumns.includes(col)) {
      setFilterColumns(prev => [...prev, col]);
      console.log(`📋 Added filter column: ${col}`);
      setDistinctValues(prev => ({ ...prev, [col]: [] }));
      fetchDistinctFor(col, date);
    }
  };

  // When the user changes the date, re-fetch distinct values for every
  // non-cascading filter column. Cascading columns refresh themselves via
  // the CascadingFilters component's own date-dependent effect; this
  // useEffect handles the gap that left SEG (and any other non-cascading
  // column) stuck on stale empty arrays after the user corrected the date
  // — the bug that produced "Loading values…" forever on 2026-06-11.
  useEffect(() => {
    if (!date || !isInitializedRef.current) return;
    const nonCascading = filterColumns.filter(
      c => !cascadingColumnHierarchy.includes(c)
    );
    if (nonCascading.length === 0) return;
    console.log(`🔄 Date changed to ${date} — refetching non-cascading filters: ${nonCascading.join(', ')}`);
    nonCascading.forEach(c => fetchDistinctFor(c, date));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [date, archDate]);

  // Data source picked (Super Admin): an archive copy holds one stock day → that is the
  // date (locked); back to Live → the live date picked on open.
  const handleArchChange = (d, copy) => {
    if (d && !archDate && date) liveDateRef.current = date;   // the live date to come back to
    setArchDate(d || '');
    setArchCopy(copy || null);
    if (d && copy) {
      setDate(copy.data_to || copy.data_from || date);
    } else if (liveDateRef.current) {
      setDate(liveDateRef.current);
    }
  };

  const handleRemoveFilterColumn = (col) => {
    setFilterColumns(prev => prev.filter(c => c !== col));
    setFilters(f => { const n = { ...f }; delete n[col]; return n; });
    setDistinctValues(prev => { const n = { ...prev }; delete n[col]; return n; });
    setLoadingValues(prev => { const n = { ...prev }; delete n[col]; return n; });
  };

  // Calculate MSA - call new calculate endpoint
  const handleCalculateMSA = async () => {
    // Use SLOCs from filters (auto-apply all filtered SLOCs)
    const slocList = filters['SLOC'] || cascadingFilterSelection['SLOC'] || [];

    if (!slocList || slocList.length === 0) {
      toast.error('Please select SLOC in filters first');
      return;
    }

    // Back-dated run (Super Admin): say what it reads and where the results go, first.
    if (archDate) {
      const ok = await confirmDialog({
        tone: 'warn',
        title: 'Run a back-dated MSA?',
        body: `MSA stock is read from ET_MSA_STK__ARCH, copy of ${archDate} (stock date ${date}), not from today's ET_MSA_STK.`,
        bullets: [
          'Pending, holds, product master and SLOC settings are today\'s (they have no archive).',
          autoStoreResults
            ? 'The results are saved as a new MSA sequence marked BACK-DATED, and Listing / Grid Builder read them as the latest MSA until the next normal MSA run.'
            : 'Auto-store is off: nothing is saved unless you press Save to Database.',
          'Recorded in the audit log under your name.',
        ],
        confirmLabel: 'Run back-dated MSA',
      });
      if (!ok) return;
    }

    setLoading(true);
    setMissingRdcs([]); // Clear previous RDC coverage warning
    const threshold = parseInt(document.getElementById('msa-threshold')?.value || 25);

    console.log('🧮 Calculating MSA:', { slocs: slocList, threshold, date, filters, autoStore: autoStoreResults, archDate });

    msaAPI.calculate({
      slocs: slocList,
      threshold,
      date,
      filters,
      auto_store_results: autoStoreResults,
      ...(archDate ? { arch_date: archDate } : {}),
    })
      .then(res => {
        console.log('✅ MSA Calculated:', res.data);
        const result = res.data?.data;
        // Defensive: if the response body could not be parsed as the expected
        // JSON envelope (e.g. an oversized/truncated payload), fail with a
        // clear message instead of a TypeError deep in the handler.
        if (!result || typeof result !== 'object') {
          const size = typeof res.data === 'string' ? ` (~${Math.round(res.data.length / 1048576)} MB raw)` : '';
          throw new Error(`Calculation finished on the server but the response could not be parsed${size}. Check the Stored Calculation Sequences list — the sequence is likely saved.`);
        }
        setCalculationResults(result); // Store for export (preview when auto-saved)
        setExpandResults(true); // Auto-expand results wrapper

        // Extract and display sequence ID (if auto-store enabled)
        const seqId = result.sequence_id;
        
        if (autoStoreResults && seqId) {
          // ✅ AUTO-STORE ENABLED: Show sequence ID and update list
          setSequenceId(seqId);
          
          // Store job info if present
          if (result.storage_job) {
            setStorageJob(result.storage_job);
            console.log(`📋 Storage job queued: ${result.storage_job.job_id} (Position: ${result.storage_job.position_in_queue})`);
          }
          
          console.log(`📦 Auto-stored with sequence ID: ${seqId}`);
          const previewNote = result.preview
            ? ` Showing first ${result.preview_rows} rows per table — full data is in the database.`
            : '';
          toast.success(`✅ Auto-saved! (Sequence: ${seqId}) - Storage in progress...${previewNote}`, { duration: 5000 });
          
          // Load the latest sequences list
          msaAPI.getStoredSequences(10)
            .then(seqRes => {
              setSequencesList(seqRes.data.data.sequences || []);
              console.log(`📋 Loaded ${seqRes.data.data.sequences.length} stored sequences`);
            })
            .catch(err => console.warn('Could not load sequences list:', err));
          
          setSaveStatus(`✅ Calculation auto-saved! Sequence: ${seqId} (Data storage in progress...)`);
        } else if (!autoStoreResults) {
          // ❌ AUTO-STORE DISABLED: Don't show sequence, user must click Save button
          setSequenceId(null);
          setStorageJob(null);
          console.log(`📋 Auto-store disabled - user must click "Save to Database" button`);
          toast.success(`✅ Calculation complete! Click "💾 Save to Database" to store.`, { duration: 5000 });
          setSaveStatus(`✅ Calculation complete! Click "Save to Database" to store results.`);
        } else {
          // Fallback
          toast.success('✅ Calculation complete!', { duration: 4000 });
          setSaveStatus(`✅ Calculation complete! Rows: ${result.row_counts.msa}`);
        }
        
        // Warn about RDCs that had no data for the selected SLOCs
        const newMissing = result.missing_rdcs || [];
        setMissingRdcs(newMissing);
        if (newMissing.length > 0) {
          const missingList = newMissing.join(', ');
          const coveredList = (result.covered_rdcs || []).join(', ') || 'none';
          toast.error(
            `RDC(s) ${missingList} have NO data for the selected SLOC(s) — they are absent from MSA results. Only ${coveredList} contributed data. Select SLOCs that exist for all RDCs.`,
            { duration: 8000 }
          );
          console.warn(`[msa] Missing RDCs: ${missingList} | Covered: ${coveredList}`);
        }

        // Surface soft-failure warnings from the backend (e.g. Step 7.5
        // variant backfill skipped because the SQL connection dropped).
        // The calculation itself succeeded — these tell the user that
        // some non-fatal slice didn't complete and the results may be
        // incomplete in a specific way.
        const warnings = result.warnings || [];
        warnings.forEach(w => {
          toast.error(`⚠️ ${w}`, { duration: 10000 });
          console.warn(`[msa] backend warning:`, w);
        });

        setLoading(false);

        // Scroll to results with a small delay to ensure DOM is updated
        setTimeout(() => {
          const resultsElement = document.querySelector('[id*="msa-results"]');
          if (resultsElement) {
            resultsElement.scrollIntoView({ behavior: 'smooth', block: 'start' });
            console.log('📍 Scrolled to results');
          }
        }, 300);
      })
      .catch(err => {
        console.error('❌ Error calculating MSA:', err);
        const timeoutMsg = err.code === 'ECONNABORTED'
          ? 'Calculation timed out. Try with fewer filters or a smaller date range.'
          : err.response?.data?.detail || err.message;
        setSaveStatus(`❌ Error: ${timeoutMsg}`);
        setLoading(false);
      });
  };

  // Display table results with proper framing
  const displayTable = (containerId, data, title) => {
    const container = document.getElementById(containerId);
    if (!container || !data || data.length === 0) {
      console.warn(`⚠️ Cannot display table ${containerId}:`, !container ? 'container not found' : 'no data');
      return;
    }

    const columns = data.length > 0 ? Object.keys(data[0]) : [];
    console.log(`📊 Displaying table ${containerId} with ${data.length} rows and ${columns.length} columns`);
    
    // Set inline style to ensure visibility, even if parent is hidden
    container.style.display = 'block';
    container.style.visibility = 'visible';
    container.className = 'card mb-4 animate-fade-in';
    
    let html = `
      <div class="card-header flex justify-between items-center">
        <div>
          <h2 class="font-semibold text-[13px] text-gray-900">${title}</h2>
          <p class="text-[10px] text-gray-500 mt-0.5">Total records: ${data.length}</p>
        </div>
        ${canExport ? `<button
          onclick="window.exportIndividualTable('${containerId}')"
          class="btn-secondary btn-sm"
        >
          <svg xmlns="http://www.w3.org/2000/svg" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>
          Export CSV
        </button>` : ''}
      </div>
      <div class="card-body">
        <div class="overflow-x-auto border border-gray-200 rounded-lg">
          <table class="w-full text-[11px]">
            <thead class="bg-gray-50 border-b-2 border-gray-200">
              <tr>
                ${columns.map(col => `<th class="px-3 py-2 text-left font-semibold text-gray-700 whitespace-nowrap">${col}</th>`).join('')}
              </tr>
            </thead>
            <tbody>
              ${data.slice(0, 100).map((row, idx) => `
                <tr class="border-b border-gray-100 hover:bg-gray-50 transition-colors ${idx % 2 === 0 ? 'bg-white' : 'bg-gray-50/30'}">
                  ${columns.map(col => `<td class="px-3 py-2 text-gray-700">${row[col] !== null && row[col] !== undefined ? row[col] : '-'}</td>`).join('')}
                </tr>
              `).join('')}
            </tbody>
          </table>
        </div>
        ${data.length > 100 ? `<div class="mt-3 p-2.5 bg-primary-50 border-l-4 border-primary-500 rounded text-[10px] text-primary-800"><strong>Showing 100 of ${data.length} rows</strong> - Export to see all</div>` : ''}
      </div>
    `;
    
    container.innerHTML = html;
  };

  // Save MSA results to database
  const handleSave = () => {
    if (!calculationResults) {
      toast.error('Please calculate MSA first');
      return;
    }

    console.log('💾 Saving MSA results to database...');
    setLoading(true);

    const threshold = parseInt(document.getElementById('msa-threshold')?.value || 25);

    msaAPI.save({
      // Calculation results
      msa: calculationResults.msa || [],
      msa_gen_clr: calculationResults.msa_gen_clr || [],
      msa_gen_clr_var: calculationResults.msa_gen_clr_var || [],
      row_counts: calculationResults.row_counts || {},
      
      // Filter information
      date_filter: date || '',
      filter_columns: filterColumns || [],
      filters: filters || {},
      threshold: threshold,
      slocs: Array.isArray(sloc) ? sloc : [sloc],
      // results of a back-dated calculation are saved marked BACK-DATED (Super Admin)
      ...(calculationResults.data_source?.arch_date ? { arch_date: calculationResults.data_source.arch_date } : {}),
    })
      .then(res => {
        console.log('✅ Saved to database:', res.data);
        const seqId = res.data.data.sequence_id;
        setSequenceId(seqId);
        setSaveStatus(`✅ Saved to database! Sequence ID: ${seqId}`);
        toast.success(`✅ Results saved! (Sequence: ${seqId})`, { duration: 4000 });
        
        // Reload sequences list
        msaAPI.getStoredSequences(10)
          .then(seqRes => {
            setSequencesList(seqRes.data.data.sequences || []);
            console.log(`📋 Reloaded ${seqRes.data.data.sequences.length} sequences`);
          })
          .catch(err => console.warn('Could not reload sequences:', err));
        
        setLoading(false);
      })
      .catch(err => {
        console.error('❌ Error saving:', err);
        const errMsg = err.response?.data?.detail || err.message;
        setSaveStatus(`❌ Error: ${errMsg}`);
        toast.error(`Error saving: ${errMsg}`);
        setLoading(false);
      });
  };

  return (
    <div className="space-y-4">
      {/* Header */}
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-3">
          <div className="p-2 bg-primary-100 rounded-lg">
            <Calculator size={20} className="text-primary-600" />
          </div>
          <div>
            <h1 className="page-title">MSA Stock Calculation</h1>
            <p className="page-subtitle">Configure filters, select SLOC codes, and calculate MSA analysis</p>
          </div>
        </div>
      </div>

      {/* Back-dated run banner (Super Admin picked an archive copy) */}
      {archDate && (
        <div className="flex items-center gap-2.5 px-3.5 py-2 rounded-lg text-xs font-semibold border bg-amber-50 border-amber-300 text-amber-800">
          <AlertTriangle size={14}/>
          <span>
            BACK-DATED RUN — ET_MSA_STK is read from the archive copy of <strong>{archDate}</strong>
            {archCopy?.data_to ? <> (stock date <strong>{archCopy.data_to}</strong>)</> : null}, not from today's table.
            Pick Live in Date &amp; Threshold › Data source to go back.
          </span>
        </div>
      )}

      {/* Data freshness alert */}
      {!archDate && dataDate && (() => {
        const diffDays = (Date.now() - new Date(dataDate).getTime()) / 86_400_000
        const isOk = diffDays < 2
        const dateFmt = new Date(dataDate).toLocaleDateString('en-IN',{day:'2-digit',month:'short',year:'numeric'})
        return (
          <div className={`flex items-center gap-2.5 px-3.5 py-2 rounded-lg text-xs font-medium border ${isOk ? 'bg-emerald-50 border-emerald-200 text-emerald-700' : 'bg-red-50 border-red-200 text-red-700'}`}>
            {isOk ? <CheckCircle2 size={14}/> : <AlertTriangle size={14}/>}
            <span>
              <strong>ET_MSA_STK</strong> data date: <strong>{dateFmt}</strong>
              {isOk
                ? ' — Data is up to date.'
                : ` — Data is ${Math.floor(diffDays)} day${Math.floor(diffDays)>1?'s':''} old. Please update the source data.`}
            </span>
          </div>
        )
      })()}

      {/* Filter Configuration Card */}
      <div className="card">
        <div className="card-header flex items-center gap-2">
          <Filter size={16} className="text-primary-600" />
          <h2 className="font-semibold text-[13px] text-gray-900">Filter Configuration</h2>
        </div>
        
        <div className="card-body space-y-4">
          {/* Select filter columns */}
          <div>
            <label className="label mb-2">Select Filter Columns</label>
            <div className="flex flex-wrap gap-1.5 mb-3">
              {filterColumns && filterColumns.length > 0 ? (
                filterColumns.map(col => (
                  <button
                    key={col}
                    onClick={() => handleRemoveFilterColumn(col)}
                    className="inline-flex items-center gap-1 px-2.5 py-1 bg-primary-100 text-primary-700 rounded-full text-[10px] font-medium hover:bg-primary-200 transition-all"
                    type="button"
                  >
                    <span>{col}</span>
                    <X size={12} />
                  </button>
                ))
              ) : (
                <p className="text-gray-400 italic text-[11px]">No filter columns selected</p>
              )}
            </div>
            <button 
              className="btn-secondary btn-sm"
              onClick={() => setShowAddColumnModal(true)}
              disabled={!allAvailableColumns || allAvailableColumns.length === filterColumns.length}
              type="button"
            >
              <Plus size={12} /> Add Column
            </button>
            {showAddColumnModal && (
              <AddFilterColumnModal
                columns={allAvailableColumns || []}
                existingFilters={filterColumns || []}
                onAdd={handleAddFilterColumn}
                onClose={() => setShowAddColumnModal(false)}
              />
            )}
          </div>

          {/* Cascading Filters (if cascade columns selected) */}
          {hasCascadingColumns && (
            <div className="border-t pt-3">
              <p className="label mb-3">Cascading Filters (Multi-select)</p>
              <CascadingFilters
                filterHierarchy={activeCascadingHierarchy}
                date={date}
                archDate={archDate}
                selectedFilters={cascadingFilterSelection}
                onSelectionChange={handleCascadingFilterSelectionChange}
                className="w-full"
              />
            </div>
          )}

          {/* Normal Filters (for non-cascading columns) */}
          {nonCascadingColumns.length > 0 && (
            <div className={`space-y-3 ${hasCascadingColumns ? 'border-t pt-3' : 'border-t pt-3'}`}>
              {nonCascadingColumns.map(col => (
                <div key={col}>
                  <p className="label mb-1.5">Filter by {col}</p>
                  <div className="flex flex-wrap gap-1.5">
                    {distinctValues[col] && distinctValues[col].length > 0 ? (
                      distinctValues[col].map(val => (
                        <button
                          key={val}
                          onClick={() => handleToggleFilterValue(col, val)}
                          className={`inline-flex items-center gap-1 px-2.5 py-1 rounded-md text-[10px] font-medium transition-all ${
                            filters[col]?.includes(val)
                              ? 'bg-red-500 hover:bg-red-600 text-white shadow-sm'
                              : 'bg-gray-100 hover:bg-gray-200 text-gray-700 border border-gray-200'
                          }`}
                          type="button"
                        >
                          <span>{val}</span>
                          {filters[col]?.includes(val) && <X size={10} />}
                        </button>
                      ))
                    ) : loadingValues[col] ? (
                      <p className="text-gray-400 italic text-[11px]">Loading values…</p>
                    ) : (
                      <p className="text-amber-600 italic text-[11px]">
                        No values for {col} on this date — try a different date.
                      </p>
                    )}
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>

      {/* Warehouse SLOC Pools (Fresh / GRT) — ARS_MSA_SLOC_SETTINGS management */}
      <div className="card">
        <div
          className="card-header flex items-center justify-between cursor-pointer hover:bg-gray-50 transition-colors"
          onClick={() => setShowSlocPanel(!showSlocPanel)}
        >
          <div className="flex items-center gap-2">
            <Warehouse size={16} className="text-primary-600" />
            <h2 className="font-semibold text-[13px] text-gray-900">Warehouse SLOC Pools (Fresh / GRT)</h2>
            <span className="text-[10px] text-gray-500">
              {slocSettings.length} SLOCs · {slocSettings.filter(s => String(s.sloc_type).toUpperCase() === 'GRT').length} GRT
            </span>
            {Object.keys(slocDirty).length > 0 && (
              <span className="text-[9px] font-bold text-amber-700 bg-amber-100 px-2 py-0.5 rounded-full border border-amber-300">
                {Object.keys(slocDirty).length} unsaved
              </span>
            )}
          </div>
          <ChevronDown size={16} className={`text-gray-500 transition-transform ${showSlocPanel ? 'rotate-180' : ''}`} />
        </div>

        {showSlocPanel && (
          <div className="card-body space-y-3">
            <div className="p-2.5 bg-blue-50 border-l-4 border-blue-400 rounded text-[10px] text-blue-800">
              <strong>Pool changes apply from the NEXT MSA generation</strong> — existing MSA rows are not rewritten.
              Each SLOC belongs to exactly one pool: FRESH (default) or GRT (growth).
            </div>

            <div className="flex items-center gap-2">
              <button
                className="btn-secondary btn-sm"
                onClick={handleSyncSlocSettings}
                disabled={slocPanelBusy || !canEdit}
                type="button"
                title={canEdit ? 'Add any SLOC present in the MSA stock view but missing here (as FRESH/active)' : NO_EDIT}
              >
                <RefreshCw size={12} /> Sync from Stock View
              </button>
              <button
                className="btn-primary btn-sm"
                onClick={handleSaveSlocSettings}
                disabled={slocPanelBusy || Object.keys(slocDirty).length === 0 || !canEdit}
                title={canEdit ? undefined : NO_EDIT}
                type="button"
              >
                <Save size={12} /> Save Changes {Object.keys(slocDirty).length > 0 ? `(${Object.keys(slocDirty).length})` : ''}
              </button>
            </div>

            {slocSettings.length === 0 ? (
              <div className="p-4 text-center text-gray-400 text-[11px]">
                No SLOC pool settings found — run migration 019 or click "Sync from Stock View".
              </div>
            ) : (
              <div className="overflow-x-auto border border-gray-200 rounded-lg max-h-80 overflow-y-auto">
                <table className="w-full text-[11px]">
                  <thead className="bg-gray-50 border-b-2 border-gray-200 sticky top-0">
                    <tr>
                      <th className="px-3 py-2 text-left font-semibold text-gray-700">SLOC</th>
                      <th className="px-3 py-2 text-left font-semibold text-gray-700">Pool</th>
                      <th className="px-3 py-2 text-center font-semibold text-gray-700">Active</th>
                      <th className="px-3 py-2 text-left font-semibold text-gray-700">Last Changed</th>
                    </tr>
                  </thead>
                  <tbody>
                    {slocSettings.map((s, idx) => (
                      <tr
                        key={s.sloc}
                        className={`border-b border-gray-100 transition-colors ${slocDirty[s.sloc] ? 'bg-amber-50' : idx % 2 === 0 ? 'bg-white' : 'bg-gray-50/30'}`}
                      >
                        <td className="px-3 py-1.5 font-mono font-medium text-gray-800">{s.sloc}</td>
                        <td className="px-3 py-1.5">
                          <div className="inline-flex rounded-full border border-gray-200 overflow-hidden">
                            {['FRESH', 'GRT'].map(t => (
                              <button
                                key={t}
                                type="button"
                                disabled={!canEdit}
                                title={canEdit ? undefined : NO_EDIT}
                                onClick={() => handleSlocFieldChange(s.sloc, { sloc_type: t })}
                                className={`px-2.5 py-0.5 text-[10px] font-semibold transition-colors ${
                                  String(s.sloc_type).toUpperCase() === t
                                    ? t === 'GRT'
                                      ? 'bg-amber-500 text-white'
                                      : 'bg-emerald-500 text-white'
                                    : 'bg-white text-gray-500 hover:bg-gray-100'
                                }`}
                              >
                                {t}
                              </button>
                            ))}
                          </div>
                        </td>
                        <td className="px-3 py-1.5 text-center">
                          <input
                            type="checkbox"
                            checked={!!s.is_active}
                            disabled={!canEdit}
                            title={canEdit ? undefined : NO_EDIT}
                            onChange={e => handleSlocFieldChange(s.sloc, { is_active: e.target.checked })}
                            className="w-3.5 h-3.5 cursor-pointer"
                          />
                        </td>
                        <td className="px-3 py-1.5 text-gray-500 text-[10px]">
                          {s.type_changed_at
                            ? `${s.updated_by || 'unknown'} · ${fmtDateTime(s.type_changed_at)}`
                            : s.updated_by || '—'}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        )}
      </div>

      {/* Date, Threshold & Presets Grid */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
        {/* Date & Threshold Selection Card */}
        <div className="card">
          <div className="card-header flex items-center gap-2">
            <Calendar size={16} className="text-primary-600" />
            <h2 className="font-semibold text-[13px] text-gray-900">Date & Threshold</h2>
          </div>

          <div className="card-body space-y-3">
            {isSuperAdmin && (
              <ArchSourcePicker
                loadCopies={(refresh) => msaAPI.archCopies(refresh)}
                value={archDate}
                onChange={handleArchChange}
                disabled={loading}
              />
            )}
            <div>
              <label className="label mb-2">Select Date</label>
              <input
                type="date"
                className="input"
                value={date}
                disabled={!!archDate}
                title={archDate ? 'Back-dated run: the date is the archive copy\'s stock date' : undefined}
                onChange={e => {
                  const newDate = e.target.value;
                  console.log('📅 Date selected:', newDate);
                  setDate(newDate);
                }}
              />
            </div>
            <div>
              <label className="label mb-2" htmlFor="msa-threshold">Threshold (pieces)</label>
              <input
                type="number"
                id="msa-threshold"
                className="input"
                defaultValue={25}
                min={0}
                placeholder="25"
                title="Pieces of one option (article + colour) in one warehouse, pending and hold included"
              />
              <p className="text-[11px] text-gray-500 mt-1">
                An option with this many pieces or fewer in a warehouse is left out.
              </p>
            </div>
          </div>
        </div>

        {/* Filter Presets Card */}
        <div className="card">
          <div className="card-header flex items-center gap-2">
            <Save size={16} className="text-primary-600" />
            <h2 className="font-semibold text-[13px] text-gray-900">Filter Presets</h2>
          </div>
          
          <div className="card-body space-y-3">
            <div>
              <label className="label mb-1.5">Select Existing Config</label>
              <select 
                className="input"
                value={selectedPreset}
                onChange={e => {
                  console.log('📝 Preset selected:', e.target.value);
                  setSelectedPreset(e.target.value);
                }}
              >
                <option value="">-- No Preset --</option>
                {Object.keys(savedPresets).length > 0 ? (
                  Object.keys(savedPresets).map(name => (
                    <option key={name} value={name}>{name}</option>
                  ))
                ) : (
                  <option disabled>No presets saved yet</option>
                )}
              </select>
              {Object.keys(savedPresets).length > 0 && (
                <p className="text-[10px] text-gray-500 mt-1">Saved: <strong>{Object.keys(savedPresets).join(', ')}</strong></p>
              )}
            </div>

            <div>
              <label className="label mb-1.5">Config Name</label>
              <input 
                type="text"
                className="input"
                value={presetName}
                onChange={e => setPresetName(e.target.value)}
                placeholder="e.g., msa_filter"
              />
            </div>

            <div className="flex gap-1.5 pt-1">
              <button 
                className="btn-primary btn-sm flex-1"
                onClick={handleSavePreset}
                disabled={!canEdit}
                title={canEdit ? undefined : NO_EDIT}
                type="button"
              >
                <Save size={12} /> Save
              </button>
              <button 
                className="btn-secondary btn-sm flex-1"
                onClick={handleLoadPreset}
                disabled={!selectedPreset}
                type="button"
              >
                <Download size={12} /> Load
              </button>
              <button 
                className="btn-danger btn-sm"
                onClick={handleDeletePreset}
                disabled={!selectedPreset || !canEdit}
                title={canEdit ? undefined : NO_EDIT}
                type="button"
              >
                <Trash2 size={12} />
              </button>
            </div>
          </div>
        </div>
      </div>

      {/* Configuration Summary Section - Shows when filters are selected */}
      {filterColumns && filterColumns.length > 0 && Object.keys(filters).some(k => filters[k]?.length > 0) && (
        <div className="card border-l-4 border-l-primary-500">
          {/* <div className="card-header">
            <h2 className="font-semibold text-[13px] text-gray-900">📋 Active Filter Configuration</h2>
          </div> */}

          {/* <div className="card-body">
            <div className="grid grid-cols-1 md:grid-cols-3 gap-4 mb-4">
              {filterColumns.map(col => (
                <div key={col}>
                  <div className="text-[10px] font-semibold text-gray-600 uppercase tracking-wide mb-1.5">{col}</div>
                  {filters[col] && filters[col].length > 0 ? (
                    <div className="flex flex-wrap gap-1">
                      {filters[col].map((val, idx) => (
                        <span
                          key={idx}
                          className="inline-flex items-center bg-primary-500 text-white px-2 py-0.5 rounded-full text-[9px] font-medium"
                        >
                          {val}
                        </span>
                      ))}
                    </div>
                  ) : (
                    <span className="text-gray-400 italic text-[10px]">No selection</span>
                  )}
                </div>
              ))}
            </div>

            <div className="pt-3 border-t border-gray-100 flex items-center justify-between">
              <div className="flex items-center gap-2">
                <span className="inline-flex items-center justify-center w-5 h-5 rounded-full bg-emerald-500 text-white text-[9px] font-bold">✓</span>
                <span className="text-[11px] text-gray-600">Status: <span className="text-emerald-600 font-semibold">Ready for Calculation</span></span>
              </div>
              <p className="text-[10px] text-gray-500">📊 <strong>{Object.values(filters).filter(v => v?.length > 0).length}</strong> filters active</p>
            </div>
          </div> */}
        </div>
      )}

      {/* MSA Calculation Section - Calculate Button & Auto-save side by side */}
      <div className="card">
        <div className="card-header">
          <h2 className="font-semibold text-[13px] text-gray-900">🧮 MSA Calculation</h2>
        </div>

        <div className="card-body">
          {/* Show selected SLOCs from filter */}
          {(filters['SLOC']?.length > 0 || cascadingFilterSelection['SLOC']?.length > 0) && (() => {
            const selectedSlocs = filters['SLOC'] || cascadingFilterSelection['SLOC'] || []
            const fewSlocs = selectedSlocs.length < 3
            return (
              <div className={`mb-4 p-3 rounded-lg border ${fewSlocs ? 'bg-amber-50 border-amber-300' : 'bg-primary-50 border-primary-200'}`}>
                <div className="flex items-center justify-between mb-1.5">
                  <div className={`text-[10px] font-semibold uppercase ${fewSlocs ? 'text-amber-700' : 'text-primary-700'}`}>
                    SLOCs to Calculate ({selectedSlocs.length})
                  </div>
                  {fewSlocs && (
                    <span className="text-[9px] font-bold text-amber-700 bg-amber-100 px-2 py-0.5 rounded-full border border-amber-300">
                      ⚠ Only {selectedSlocs.length} SLOC{selectedSlocs.length > 1 ? 's' : ''} — MSA will cover limited warehouses. Use "Select All" to include all SLOCs.
                    </span>
                  )}
                </div>
                <div className="flex flex-wrap gap-1.5">
                  {selectedSlocs.map(slocCode => (
                    <span key={slocCode} className={`inline-flex items-center px-2 py-0.5 rounded-full text-[10px] font-medium ${fewSlocs ? 'bg-amber-500 text-white' : 'bg-primary-500 text-white'}`}>
                      {slocCode}
                    </span>
                  ))}
                </div>
              </div>
            )
          })()}

          {/* Missing RDC warning banner */}
          {missingRdcs.length > 0 && (
            <div className="mb-4 p-3 rounded-lg border bg-red-50 border-red-300 flex items-start gap-2">
              <AlertTriangle size={14} className="text-red-600 mt-0.5 shrink-0" />
              <div>
                <div className="text-[10px] font-bold text-red-700 uppercase mb-0.5">RDC Coverage Warning</div>
                <div className="text-[11px] text-red-700">
                  <strong>{missingRdcs.join(', ')}</strong> {missingRdcs.length === 1 ? 'has' : 'have'} no data for the selected SLOC(s) and {missingRdcs.length === 1 ? 'is' : 'are'} absent from MSA results.
                  Select SLOCs that exist in all chosen RDCs, or use "Select All" SLOCs.
                </div>
              </div>
            </div>
          )}

          {/* Calculate Button & Auto-save side by side */}
          <div className="flex items-center gap-3">
            <button
              className="btn-primary flex-1"
              onClick={() => {
                const selectedSlocs = filters['SLOC'] || cascadingFilterSelection['SLOC'] || [];
                console.log('🧮 Calculate MSA clicked. SLOCs:', selectedSlocs, 'Threshold:', document.getElementById('msa-threshold')?.value);
                if (!selectedSlocs || selectedSlocs.length === 0) {
                  console.warn('⚠️ No SLOC selected in filters');
                  toast.error('Please select SLOC in filters first');
                  return;
                }
                // Set sloc state and trigger calculation
                setSloc(selectedSlocs);
                handleCalculateMSA();
              }}
              disabled={loading || !canRun || (!filters['SLOC']?.length && !cascadingFilterSelection['SLOC']?.length)}
              title={canRun ? undefined : NO_RUN}
              type="button"
            >
              {loading ? '⏳ Calculating...' : '🧮 Calculate MSA'}
            </button>

            <label className="flex items-center gap-2 p-3 bg-gray-50 rounded-lg hover:bg-gray-100 cursor-pointer transition-colors border border-gray-200 whitespace-nowrap">
              <input
                type="checkbox"
                checked={autoStoreResults}
                onChange={(e) => setAutoStoreResults(e.target.checked)}
                disabled={!canRun}
                title={canRun ? undefined : NO_RUN}
                className="w-4 h-4 cursor-pointer"
              />
              <span className="text-[11px] font-medium text-gray-700">
                Auto-save
              </span>
            </label>
          </div>
        </div>
      </div>

<div className="space-y-4">
        {/* Results Sections Wrapper */}
        {calculationResults && (
          <div className="space-y-4">
            {/* Results Header */}
            <div className="card border-l-4 border-l-emerald-500 bg-emerald-50/50">
              <div className="card-header bg-gradient-to-r from-emerald-50 to-white flex items-center justify-between cursor-pointer hover:bg-emerald-100/30 transition-colors" onClick={() => setExpandResults(!expandResults)}>
                <h2 className="font-semibold text-[13px] text-emerald-900">📊 Calculation Results</h2>
                <ChevronDown size={16} className={`text-emerald-600 transition-transform ${expandResults ? 'rotate-180' : ''}`} />
              </div>
              <div className="card-body space-y-3">
                {/* Sequence ID Section */}
                {sequenceId && (
                  <div className="p-3 bg-blue-50 rounded-lg border-l-4 border-l-blue-500">
                    <div className="flex items-center justify-between">
                      <div>
                        <div className="text-[10px] font-semibold text-blue-700 uppercase">Database Sequence ID</div>
                        <div className="text-[15px] font-bold text-blue-900 font-mono mt-0.5">#{sequenceId}</div>
                        <p className="text-[9px] text-blue-600 mt-1">Results stored in database and accessible via API</p>
                      </div>
                      <button
                        onClick={() => {
                          const link = document.createElement('a');
                          link.href = `#sequence-${sequenceId}`;
                          link.textContent = 'View';
                          console.log(`📂 Sequence ${sequenceId} - View stored data`);
                          toast(`Sequence #${sequenceId} is in the list Stored Calculation Sequences below`, { icon: 'ℹ️' });
                        }}
                        className="btn-primary btn-sm"
                      >
                        📋 View in Database
                      </button>
                    </div>
                  </div>
                )}
                
                {/* Storage Job Status Section */}
                {storageJob && (
                  <div className="p-3 bg-amber-50 rounded-lg border-l-4 border-l-amber-500">
                    <div className="flex items-center justify-between">
                      <div>
                        <div className="text-[10px] font-semibold text-amber-700 uppercase">Background Data Storage</div>
                        <div className="text-[13px] font-medium text-amber-900 mt-0.5">
                          🔄 {storageJob.status === 'queued' ? `Queued (Position: ${storageJob.position_in_queue})` : storageJob.status.toUpperCase()}
                        </div>
                        <p className="text-[9px] text-amber-600 mt-1">
                          {storageJob.total_rows ? `${storageJob.total_rows.toLocaleString()} rows queued for storage` : 'Processing...'}
                        </p>
                      </div>
                      <button
                        onClick={() => {
                          console.log(`📋 Checking job status: ${storageJob.job_id}`);
                          toast(`Job ID: ${storageJob.job_id}\nStatus: ${storageJob.status}`, { icon: 'ℹ️' });
                        }}
                        className="btn-secondary btn-sm"
                      >
                        🔍 Job Status
                      </button>
                    </div>
                  </div>
                )}
                
                {/* Results Summary Grid */}
                <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
                  {calculationResults.msa && calculationResults.msa.length > 0 && (
                    <div className="p-3 bg-white rounded-lg border border-emerald-200">
                      <div className="text-[10px] font-semibold text-gray-600 uppercase">MSA Total</div>
                      <div className="text-[16px] font-bold text-emerald-600 mt-1">{calculationResults.msa.length}</div>
                      <p className="text-[10px] text-gray-500 mt-1">records processed</p>
                    </div>
                  )}
                  {calculationResults.msa_gen_clr && calculationResults.msa_gen_clr.length > 0 && (() => {
                    const rows = calculationResults.msa_gen_clr;
                    const optCount = new Set(rows.map(r =>
                      `${r.MAJ_CAT ?? r.maj_cat ?? ''}|${r.GEN_ART_NUMBER ?? r.gen_art_number ?? ''}|${r.CLR ?? r.clr ?? ''}`
                    )).size;
                    const qtySum = rows.reduce((s, r) => s + (parseFloat(r.FNL_Q ?? r.fnl_q ?? 0) || 0), 0);
                    return (
                      <div className="p-3 bg-white rounded-lg border border-blue-200">
                        <div className="text-[10px] font-semibold text-gray-600 uppercase">Generated Articles (ARS_MSA_GEN_ART)</div>
                        <div className="text-[16px] font-bold text-blue-600 mt-1">
                          {optCount.toLocaleString()} <span className="text-[10px] font-normal text-gray-500">OPTs</span>
                          <span className="mx-2 text-gray-300">·</span>
                          {Math.round(qtySum).toLocaleString()} <span className="text-[10px] font-normal text-gray-500">qty</span>
                        </div>
                        <p className="text-[10px] text-gray-500 mt-1">
                          {rows.length.toLocaleString()} rows · distinct MAJ+GEN+CLR · Σ FNL_Q
                        </p>
                      </div>
                    );
                  })()}
                  {calculationResults.msa_gen_clr_var && calculationResults.msa_gen_clr_var.length > 0 && (
                    <div className="p-3 bg-white rounded-lg border border-purple-200">
                      <div className="text-[10px] font-semibold text-gray-600 uppercase">Variant Articles</div>
                      <div className="text-[16px] font-bold text-purple-600 mt-1">{calculationResults.msa_gen_clr_var.length}</div>
                      <p className="text-[10px] text-gray-500 mt-1">variant article records</p>
                    </div>
                  )}
                </div>

                {/* Per-pool (FRESH / GRT) tiles — counts by ALLOC_TYPE on the MSA rows.
                    When the response is a preview slice, counts reflect the preview only. */}
                {calculationResults.msa && calculationResults.msa.length > 0 && (() => {
                  const rows = calculationResults.msa;
                  const typeOf = r => String(r.ALLOC_TYPE ?? r.alloc_type ?? 'FRESH').trim().toUpperCase();
                  const grtCount = rows.filter(r => typeOf(r) === 'GRT').length;
                  const freshCount = rows.length - grtCount;
                  const scopeNote = calculationResults.preview
                    ? `of first ${rows.length.toLocaleString()} preview rows`
                    : `of ${rows.length.toLocaleString()} MSA rows`;
                  return (
                    <div className="grid grid-cols-2 gap-4">
                      <div className="p-3 bg-white rounded-lg border border-emerald-200">
                        <div className="text-[10px] font-semibold text-gray-600 uppercase">FRESH Pool Rows</div>
                        <div className="text-[16px] font-bold text-emerald-600 mt-1">{freshCount.toLocaleString()}</div>
                        <p className="text-[10px] text-gray-500 mt-1">{scopeNote}</p>
                      </div>
                      <div className="p-3 bg-white rounded-lg border border-amber-200">
                        <div className="text-[10px] font-semibold text-gray-600 uppercase">GRT Pool Rows</div>
                        <div className="text-[16px] font-bold text-amber-600 mt-1">{grtCount.toLocaleString()}</div>
                        <p className="text-[10px] text-gray-500 mt-1">{scopeNote}</p>
                      </div>
                    </div>
                  );
                })()}
              </div>
            </div>
          </div>
        )}

        {/* Result Tables Container - ALWAYS in DOM (outside conditional), shown/hidden with inline styles */}
        <div style={{ display: calculationResults && expandResults ? 'block' : 'none' }} className="border-t-2 border-gray-100 pt-4 space-y-4 transition-all duration-300">
          <div id="msa-results"></div>
          <div id="gen-clr-results"></div>
          <div id="variants-results"></div>
        </div>

        {/* Export & Save Actions */}
        <div className="flex gap-2 sticky bottom-4">
          {calculationResults && canExport && (
            <button
              className="btn-secondary flex-1"
              onClick={exportAllResults}
              type="button"
            >
              <Download size={14} /> Export All Results as CSV
            </button>
          )}
          {/* Conditional Save Button: Only show when auto-save is DISABLED */}
          {!autoStoreResults && (
            <button 
              className="btn-success flex-1"
              onClick={() => {
                console.log('💾 Save to Database clicked');
                if (!calculationResults) {
                  console.warn('⚠️ No calculation results');
                  toast.error('Please calculate MSA first');
                  return;
                }
                handleSave();
              }}
              disabled={!calculationResults || loading || !canRun}
              title={canRun ? undefined : NO_RUN}
              type="button"
            >
              {loading ? '⏳ Saving...' : '💾 Save to Database'}
            </button>
          )}
        </div>
      </div>

      {/* Status Messages */}
      {saveStatus && (
        <div className={`card border-l-4 ${saveStatus.includes('✅') || saveStatus.includes('Successfully') 
          ? 'border-l-emerald-500 bg-emerald-50/50' 
          : 'border-l-red-500 bg-red-50/50'
        }`}>
          <div className="card-body">
            <div className={`font-semibold text-[11px] ${saveStatus.includes('✅') || saveStatus.includes('Successfully')
              ? 'text-emerald-700' 
              : 'text-red-700'
            }`}>
              {saveStatus}
            </div>
            {token && <div className="text-[10px] text-emerald-600 mt-1.5">✅ Token: {token}</div>}
          </div>
        </div>
      )}

      {/* Stored Sequences History Section */}
      <div className="card border-l-4 border-l-purple-500 bg-purple-50/50">
        <div className="card-header bg-gradient-to-r from-purple-50 to-white flex items-center justify-between cursor-pointer hover:bg-purple-100/30 transition-colors">
          <h2 className="font-semibold text-[13px] text-purple-900">📦 Stored Calculation Sequences</h2>
          <button
            onClick={() => {
              msaAPI.getStoredSequences(10)
                .then(res => {
                  setSequencesList(res.data.data.sequences || []);
                  console.log('✅ Refreshed sequences list');
                  toast.success('Sequences list updated');
                })
                .catch(err => {
                  console.error('Error loading sequences:', err);
                  toast.error('Could not load sequences');
                });
            }}
            className="btn-secondary btn-sm text-[10px] px-2 py-1"
            title="Refresh stored sequences list"
          >
            🔄 Refresh
          </button>
        </div>
        <div className="card-body">
          {sequencesList && sequencesList.length > 0 ? (
            <div className="space-y-2 max-h-60 overflow-y-auto">
              {sequencesList.map((seq, idx) => (
                <div key={seq.sequence_id || idx} className="p-2 bg-white rounded border border-purple-200 hover:border-purple-400 transition-colors">
                  <div className="flex items-center justify-between">
                    <div className="flex-1">
                      <div className="flex items-center gap-2">
                        <span className="font-mono font-bold text-purple-700">#{seq.sequence_id}</span>
                        <span className="text-[10px] bg-purple-100 text-purple-700 px-1.5 py-0.5 rounded">
                          {fmtDateTime(seq.calculation_date)}
                        </span>
                        {seq.data_source && (
                          <span className="text-[9px] font-semibold bg-amber-100 text-amber-800 px-1.5 py-0.5 rounded" title={seq.data_source}>
                            BACK-DATED
                          </span>
                        )}
                      </div>
                      {seq.data_source && (
                        <div className="text-[9px] text-amber-700 mt-0.5">{seq.data_source}</div>
                      )}
                      <div className="text-[10px] text-gray-600 mt-1">
                        📊 {seq.msa_row_count} Total | 🎨 {seq.gen_color_row_count} Gen Articles | 🔸 {seq.color_variant_row_count} Var Articles
                      </div>
                      {seq.created_by && (
                        <div className="text-[9px] text-gray-500 mt-0.5">By: {seq.created_by}</div>
                      )}
                    </div>
                    <button
                      onClick={() => {
                        msaAPI.getSequenceSummary(seq.sequence_id)
                          .then(res => {
                            const summary = res.data.data;
                            console.log('📋 Sequence summary:', summary);
                            toast.success(`Sequence ${seq.sequence_id}: ${summary.row_counts.msa} MSA | ${summary.row_counts.msa_gen_clr} Colors`, { duration: 4000 });
                          })
                          .catch(err => {
                            console.error('Error loading summary:', err);
                            toast.error('Could not load sequence summary');
                          });
                      }}
                      className="btn-secondary btn-sm text-[9px] px-1.5 py-0.5 whitespace-nowrap"
                    >
                      📋 Details
                    </button>
                  </div>
                </div>
              ))}
            </div>
          ) : (
            <div className="p-4 text-center text-gray-400 text-[11px]">
              No stored sequences yet. Run a calculation to create a new sequence.
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

