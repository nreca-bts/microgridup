import { showProblem } from './projectForm.js';
import { wizardProperties } from './projectDraft.js';
import { METHODS_WITH_COUNTS, METHODS_THAT_ASSIGN_LOADS, getTickedCriticalLoads, collectPartitionParams } from './partitionInputs.js';

// Construct the same server payload for a new project and an edited one.
// Keep all fields in place if a validation step or the request fails.
export function collectRunInputs(in_data) {
    if (!window.filename || !window.circuitVersion) {
        const target = document.getElementById('wizard').checked ? '#circuitCreator .div--singleButtonDiv button'
            : document.getElementById('upload').checked ? '#upload-file-btn' : '#wizard';
        showProblem('Upload or submit the circuit in Step 1.', target);
        return;
    }
    const criticalLoads = getTickedCriticalLoads();
    if (!criticalLoads.length) {
        showProblem('Select at least one critical load.', '#criticalLoadsSelect input');
        return;
    }
    // Do not proceed if no partition method is specified.
    const partitionMethodValue = document.getElementById('partitionMethod').value;
    const oldPartitionDiv = document.getElementById('oldPartitionDiv');
    if (partitionMethodValue === '' && (!oldPartitionDiv || oldPartitionDiv.offsetParent === null)) {
        showProblem('Choose a partitioning method.', '#partitionMethod');
        return;
    }
    // - Do not proceed if the partitions haven't been previewed. Branch, Bottom-Up and Critical Loads make their microgrids at Preview, and the
    //   page forgets a preview when the critical loads, the method, the count of microgrids or the circuit change after it
    const methodMakesPreview = METHODS_WITH_COUNTS.includes(partitionMethodValue);
    if (methodMakesPreview && window.previewedMicrogrids === null) {
        showProblem('Preview the partitions before running.', '#previewPartitionsButton');
        return;
    }
    if (document.getElementById('partitionOverrideReview')) {
        showProblem('Review any remaining overrides before running.', '#discardPartitionOverrides');
        return;
    }
    const form = new FormData(document.getElementById('modelInfoForm'));
    form.append('circuit_version', window.circuitVersion);
    form.append('onEditFlow', window.onEditFlow);
    for (const id of ['backupForm', 'techParamForm']) {
        for (const [name, value] of new FormData(document.getElementById(id))) form.append(name, value);
    }
    // Specify circuit location. An edited project uses its saved circuit only until a circuit is uploaded or submitted again. After that,
    // window.filename is the new circuit's path in the uploads folder, while the circuitPostCreation field still shows the saved file's name.
    const dssPath = document.getElementById('circuitPostCreation');
    if (dssPath == undefined || window.filename !== dssPath.value) {
        form.append('DSS_PATH','Direct to uploads folder.');
    } else {
        form.append('DSS_PATH',dssPath.value);
    }
    // Specify outages path if reused.
    const outages_path = document.getElementsByName('HISTORICAL_OUTAGES')[0].value;
    if (outages_path == '' || outages_path.includes('fakepath')) {
        form.append('OUTAGES_PATH','Check files');
    } else {
        form.append('OUTAGES_PATH',outages_path);
    }
    // Append CRITICAL_LOADS.
    form.append('CRITICAL_LOADS',JSON.stringify(criticalLoads));
    // Append MG_DEF_METHOD.
    // - A run after a preview must use exactly the microgrids on the preview map. They are sent as finished microgrids with no method, the way
    //   an edited project sends its saved microgrids, so that the server uses them as they are instead of partitioning the circuit again
    form.append('MG_DEF_METHOD', methodMakesPreview ? '' : partitionMethodValue);
    // - Load Grouping and Manual send what the user assigned and typed, collected as for their preview, so the run makes the microgrids of the
    //   preview. A finished preview is sent as its microgrids, and an edited project that keeps its saved partition sends its saved microgrids
    let PARTITION_PARAMS = {
        pairings: {},
        gen_obs_existing: {},
        gen_bus: {},
        switch: {},
        mg_name: {}
    };
    if (METHODS_THAT_ASSIGN_LOADS.includes(partitionMethodValue)) {
        PARTITION_PARAMS = collectPartitionParams();
        if (PARTITION_PARAMS === null) {
            return;
        }
    } else if (methodMakesPreview) {
        PARTITION_PARAMS = window.previewedMicrogrids;
    } else if ((document.getElementById('circuitPostCreation')) && (partitionMethodValue == '')) {
        PARTITION_PARAMS = in_data.MICROGRIDS;
    }
    form.append('PARTITION_PARAMS',JSON.stringify(PARTITION_PARAMS));
    // - Append mgQuantity, the count of microgrids of the preview. Load Grouping and Manual have no count of their own to send
    form.append('mgQuantity', methodMakesPreview ? document.getElementById('partitionCount').value || 0 : 0);

    // Previews and saved studies already use the resolved server names.
    // Without a preview, manually assigned groups use all project defaults.
    const mgParameterOverrides = window.reoptParametersModel.getExportData();
    if (METHODS_THAT_ASSIGN_LOADS.includes(partitionMethodValue) && !window.previewedMicrogrids) {
        for (const [id, name] of Object.entries(PARTITION_PARAMS.mg_name)) {
            mgParameterOverrides[name || id] = {reopt_inputs: {}};
        }
    }
    form.append('mgParameterOverrides', JSON.stringify(mgParameterOverrides));

    // Hourly profiles already travel in the CSV. Keep the editor intact if
    // the server rejects this run, and reuse the saved wizard only for its circuit.
    const elements = window.circuitModel.getElements();
    const savedWizard = dssPath?.value === 'circuit.dss' && window.filename === dssPath.value;
    const properties = elements.length ? wizardProperties(elements) : savedWizard && in_data.jsCircuitModel;
    if (Array.isArray(properties) && properties.length) {
        form.append('jsCircuitModel', JSON.stringify(properties.map(element => JSON.stringify(element))));
        // The site inputs are outside both forms. Keep the exact wizard center on edits.
        form.append('latitude', document.getElementById('latitude').value);
        form.append('longitude', document.getElementById('longitude').value);
    }
    return form;
}
