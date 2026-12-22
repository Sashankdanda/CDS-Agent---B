"""End-to-end Slice 3C orchestrator: Approval Gate -> Cube -> Consumption -> Static Validation.

Never bypasses ``PlanApprovalService``, never performs SAP ADT writes/activations,
and never claims live SAC connectivity.
"""

from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Optional, Set

from src.services.analytical_cds_generation.approval import (
    PlanApprovalRecord,
    PlanApprovalService,
)
from src.services.analytical_cds_generation.compatibility import CompatibilityEngine
from src.services.analytical_cds_generation.generation.consumption_generator import (
    ConsumptionCDSGenerator,
)
from src.services.analytical_cds_generation.generation.cube_generator import CubeCDSGenerator
from src.services.analytical_cds_generation.generation.generated_cds_validator import (
    GeneratedCDSValidator,
)
from src.services.analytical_cds_generation.generation.models import (
    CDSGenerationResult,
    CDSValidationReport,
    FormulaPlacementEntry,
    ParameterPropagationEntry,
    SACReadinessReport,
    make_not_run_validation_report,
)
from src.services.analytical_cds_generation.models import AnalyticalModel
from src.services.analytical_cds_generation.parameters import ParameterDependencyPlanner


class CDSGenerationOrchestrator:
    """Coordinates approval verification, Cube/Consumption generation, and static validation."""

    def __init__(
        self,
        cube_generator: Optional[CubeCDSGenerator] = None,
        consumption_generator: Optional[ConsumptionCDSGenerator] = None,
    ) -> None:
        self.cube_generator = cube_generator or CubeCDSGenerator()
        self.consumption_generator = consumption_generator or ConsumptionCDSGenerator()

    def generate(
        self,
        model: AnalyticalModel,
        approval: Optional[PlanApprovalRecord],
        *,
        model_version: int = 1,
        existing_sql_view_names: Optional[Set[str]] = None,
        check_catalog_sql_names: bool = False,
        catalog_db_path: Optional[Path] = None,
    ) -> CDSGenerationResult:
        """Generate Cube and Consumption CDS DDL only for an approved, unmodified ``AnalyticalModel``."""
        # 1. Mandatory approval gate (missing, invalid, stale hash, or version mismatch -> BLOCKED)
        if approval is None:
            errs = ["Generation blocked: missing PlanApprovalRecord."]
            return CDSGenerationResult(
                analytical_model_id=model.model_id,
                approved_model_hash="",
                model_version=model_version,
                sap_release=model.sap_release,
                generation_status="BLOCKED",
                validation_status="NOT_RUN",
                validation=make_not_run_validation_report(errors=errs),
                errors=errs,
            )

        if approval.status != "APPROVED":
            errs = [f"Generation blocked: plan approval status is '{approval.status}', expected 'APPROVED'."]
            return CDSGenerationResult(
                analytical_model_id=model.model_id,
                approved_model_hash=approval.plan_hash,
                model_version=model_version,
                sap_release=model.sap_release,
                generation_status="BLOCKED",
                validation_status="NOT_RUN",
                validation=make_not_run_validation_report(errors=errs),
                errors=errs,
            )

        if not PlanApprovalService.verify_approval(approval, model, model_version=model_version):
            errs = [
                "Generation blocked: analytical model hash or version does not match the approved plan snapshot. "
                "Re-review and re-approve the modified plan before generating DDL."
            ]
            return CDSGenerationResult(
                analytical_model_id=model.model_id,
                approved_model_hash=approval.plan_hash,
                model_version=model_version,
                sap_release=model.sap_release,
                generation_status="BLOCKED",
                validation_status="NOT_RUN",
                validation=make_not_run_validation_report(errors=errs),
                errors=errs,
            )

        # 2. Target SAP release gate
        if not CompatibilityEngine.is_supported_release(model.sap_release):
            errs = [f"Generation blocked: unsupported SAP S/4HANA release '{model.sap_release}'."]
            return CDSGenerationResult(
                analytical_model_id=model.model_id,
                approved_model_hash=approval.plan_hash,
                model_version=model_version,
                sap_release=model.sap_release,
                generation_status="BLOCKED",
                validation_status="NOT_RUN",
                validation=make_not_run_validation_report(errors=errs),
                errors=errs,
            )

        # 3. Pre-generation parameter propagation verification (using actual source parameter types)
        warnings: List[str] = []
        param_objects = []
        for sv in model.source_views:
            sv_type_map: Dict[str, str] = {
                str(k).strip().lower(): str(v).strip()
                for k, v in (sv.parameter_types or {}).items()
                if str(k).strip()
            }
            sv_params = []
            for pn in sv.parameters:
                ptype = sv_type_map.get(pn.strip().lower(), "")
                if not ptype:
                    warnings.append(
                        f"Source view '{sv.cds_view_name}' declares parameter '{pn}' without an explicit "
                        "source data type in parameter_types; type compatibility cannot be verified "
                        "(REQUIRES_VALIDATION)."
                    )
                sv_params.append({"name": pn, "data_type": ptype})
            param_objects.append({
                "object_name": sv.cds_view_name,
                "cds_layer": sv.vdm_layer or "BASIC",
                "parameters": sv_params,
                "source_objects": [],
            })
        param_objects.append({
            "object_name": model.cube_name,
            "cds_layer": "CUBE",
            "parameters": [{"name": p.name, "data_type": p.data_type} for p in model.parameters],
            "parameter_forwarding": {p.name: f"$parameters.{p.name}" for p in model.parameters},
            "source_objects": [sv.cds_view_name for sv in model.source_views],
        })
        param_errors = ParameterDependencyPlanner.validate_propagation(param_objects)
        if param_errors:
            dedup_warnings = list(dict.fromkeys(warnings))
            return CDSGenerationResult(
                analytical_model_id=model.model_id,
                approved_model_hash=approval.plan_hash,
                model_version=model_version,
                sap_release=model.sap_release,
                generation_status="BLOCKED",
                validation_status="NOT_RUN",
                validation=make_not_run_validation_report(errors=param_errors, warnings=dedup_warnings),
                warnings=dedup_warnings,
                errors=param_errors,
            )

        if model.authorization_check == "#CHECK" and model.dcl_required:
            warnings.append(
                "Authorization posture is #CHECK: matching DCL access control is NOT auto-generated in Slice 3C "
                "and requires an explicit approved authorization requirement."
            )

        # 4. Generate Cube CDS
        cube_result = self.cube_generator.generate(model)
        warnings.extend(cube_result.warnings)
        if not cube_result.success or cube_result.artifact is None:
            dedup_warnings = list(dict.fromkeys(warnings))
            cube_errs = list(cube_result.errors)
            return CDSGenerationResult(
                analytical_model_id=model.model_id,
                approved_model_hash=approval.plan_hash,
                model_version=model_version,
                sap_release=model.sap_release,
                generation_status="FAILED",
                validation_status="NOT_RUN",
                cube=cube_result,
                validation=make_not_run_validation_report(errors=cube_errs, warnings=dedup_warnings),
                formula_placement_report=list(cube_result.formula_placements),
                warnings=dedup_warnings,
                errors=cube_errs,
            )

        # 5. Generate Consumption CDS strictly on top of generated Cube
        cons_result = self.consumption_generator.generate(
            model,
            cube_result,
            existing_sql_view_names=existing_sql_view_names,
            check_catalog_sql_names=check_catalog_sql_names,
            catalog_db_path=catalog_db_path,
        )
        warnings.extend(cons_result.warnings)
        formula_report: List[FormulaPlacementEntry] = (
            list(cube_result.formula_placements) + list(cons_result.formula_placements)
        )
        if not cons_result.success or cons_result.artifact is None:
            dedup_warnings = list(dict.fromkeys(warnings))
            cons_errs = list(cons_result.errors)
            return CDSGenerationResult(
                analytical_model_id=model.model_id,
                approved_model_hash=approval.plan_hash,
                model_version=model_version,
                sap_release=model.sap_release,
                cube_cds_name=cube_result.artifact.entity_name,
                cube_ddl_source=cube_result.artifact.ddl_source,
                generation_status="FAILED",
                validation_status="NOT_RUN",
                cube=cube_result,
                consumption=cons_result,
                validation=make_not_run_validation_report(errors=cons_errs, warnings=dedup_warnings),
                formula_placement_report=formula_report,
                warnings=dedup_warnings,
                errors=cons_errs,
            )

        # 6. Run 18-check static validation
        validation: CDSValidationReport = GeneratedCDSValidator.validate(model, cube_result, cons_result)
        warnings.extend(validation.warnings)

        # 7. Parameter propagation report
        cube_art = cube_result.artifact
        cons_art = cons_result.artifact
        cube_params_low = {p.lower() for p in cube_art.parameters_declared}
        cons_params_low = {p.lower() for p in cons_art.parameters_declared}
        param_report: List[ParameterPropagationEntry] = [
            ParameterPropagationEntry(
                parameter_name=p.name,
                data_type=p.data_type,
                declared_in_cube=(p.name.lower() in cube_params_low),
                declared_in_consumption=(p.name.lower() in cons_params_low),
                forwarded_sources=dict(p.source_mappings),
                valid=(p.name.lower() in cube_params_low and p.name.lower() in cons_params_low),
                note=(
                    "Propagated across Cube and Consumption."
                    if (p.name.lower() in cube_params_low and p.name.lower() in cons_params_low)
                    else "Parameter missing from Cube or Consumption declaration."
                ),
            )
            for p in model.parameters
        ]

        # 8. Honest offline SAC Live InA readiness assessment
        sac_findings: List[str] = []
        has_dims = bool(model.keys or model.dimensions)
        has_meas = bool(model.measures)
        curr_ok = all(
            (m.data_type.upper() != "CURR") or bool(m.currency_reference)
            for m in model.measures
        )
        unit_ok = all(
            (m.data_type.upper() != "QUAN") or bool(m.quantity_reference)
            for m in model.measures
        )
        sem_complete = curr_ok and unit_ok
        query_anns_ok = (
            "provider contract analytical_query" in cons_art.ddl_source
            or "@Analytics.query: true" in cons_art.ddl_source
        )
        labels_ok = "@EndUserText.label" in cube_art.ddl_source and "@EndUserText.label" in cons_art.ddl_source
        params_ok = all(pr.valid for pr in param_report)
        agg_safe = validation.valid

        if not has_meas:
            sac_findings.append("No measures exposed in AnalyticalModel.")
        if not sem_complete:
            sac_findings.append("One or more CURR/QUAN measures lack explicit currency/unit references.")
        if cons_art.entity_type == "CLASSIC_ANALYTICAL_QUERY":
            sac_findings.append("Classic DDIC analytical query used; transient analytical projection is preferred for SAC Live InA.")
        if model.authorization_check == "#CHECK":
            sac_findings.append("Cube DCL role required before production SAC Live InA access.")

        sac_readiness = SACReadinessReport(
            design_ready=(validation.valid and has_dims and has_meas and sem_complete and query_anns_ok and params_ok and agg_safe),
            query_type=cons_art.entity_type,
            has_dimensions=has_dims,
            has_measures=has_meas,
            currency_unit_semantics_complete=sem_complete,
            analytical_query_annotations_present=query_anns_ok,
            labels_present=labels_ok,
            parameters_forwarded=params_ok,
            aggregation_semantics_safe=agg_safe,
            activation_performed=False,
            sac_connection_tested=False,
            findings=sac_findings,
        )

        gen_status = (
            "FAILED"
            if not validation.valid
            else ("GENERATED_WITH_WARNINGS" if warnings else "GENERATED")
        )
        return CDSGenerationResult(
            analytical_model_id=model.model_id,
            approved_model_hash=approval.plan_hash,
            model_version=model_version,
            sap_release=model.sap_release,
            cube_cds_name=cube_art.entity_name,
            cube_ddl_source=cube_art.ddl_source,
            consumption_cds_name=cons_art.entity_name,
            consumption_ddl_source=cons_art.ddl_source,
            generation_status=gen_status,
            validation_status=validation.status,
            cube=cube_result,
            consumption=cons_result,
            validation=validation,
            formula_placement_report=formula_report,
            parameter_propagation_report=param_report,
            sac_readiness=sac_readiness,
            activation_status="NOT_PERFORMED",
            sac_connection_tested=False,
            warnings=list(dict.fromkeys(warnings)),
            errors=list(validation.errors),
            metadata={
                "cube_templates": cube_art.template_ids_used,
                "consumption_templates": cons_art.template_ids_used,
                "dcl_generated": False,
                "datasphere_artifacts_generated": False,
            },
        )
