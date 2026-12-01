"""Non-mutating rehire preflight.

A rehire must not rewrite the current Employee dates until every consumer can
resolve an explicit employment-period ID. This proposal is intentionally not a
contract, an approved settlement, or a determination of legal seniority.
"""
from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True)
class RehireProposal:
    former_admission: date
    former_termination: date
    new_admission: date
    prior_salary: int
    initial_salary: int
    gap_days: int
    warnings: tuple[str, ...]


def propose_rehire(*, employee_status, company_status, former_admission,
                   former_termination, new_admission, initial_salary, prior_salary,
                   today, exit_status=None, exit_date=None, exit_reason=None,
                   settlement_status=None, later_salary_exists=False):
    if company_status == "Archivada" or employee_status != "Desvinculado":
        raise ValueError("El reingreso exige un legajo desvinculado en una empresa activa.")
    if not former_admission or not former_termination or former_termination < former_admission:
        raise ValueError("El vínculo anterior requiere fechas de ingreso y egreso verificadas.")
    if exit_status is not None and (exit_status != "Efectivo" or exit_date != former_termination):
        raise ValueError("El procedimiento de egreso no coincide con el cierre del vínculo anterior.")
    if exit_reason == "death":
        raise ValueError("Un egreso por fallecimiento exige revisión; no se admite reingreso.")
    if not former_termination < new_admission <= today:
        raise ValueError("El nuevo ingreso debe ser posterior al egreso y no puede ser futuro.")
    if type(initial_salary) is not int or not 0 < initial_salary <= 2_147_483_647:
        raise ValueError("Ingresá un salario inicial positivo en guaraníes.")
    if later_salary_exists:
        raise ValueError("Existen cambios salariales posteriores al egreso; revisá su período antes de continuar.")
    warnings = [
        "La antigüedad jurídica requiere determinar la continuidad del vínculo; no se reinicia ni se acumula automáticamente.",
        "No se trasladan vacaciones, anticipos ni importes de liquidaciones anteriores sin revisión.",
        "El salario nuevo se propone únicamente para el nuevo período.",
    ]
    if settlement_status != "Pagada":
        warnings.append("El pago de la liquidación anterior no está acreditado en el sistema; conserva su trámite separado.")
    if exit_status is None:
        warnings.append("No existe un egreso formal vinculado; verificá el respaldo del cierre histórico.")
    return RehireProposal(
        former_admission, former_termination, new_admission, prior_salary,
        initial_salary, (new_admission - former_termination).days - 1, tuple(warnings),
    )
