"""
Created as part of the C-NEMS Project.

Written by:  J. F. Hyink
Written with:  Claude Opus 5.5 (Anthropic)
Contact:  jeff@westernspark.us
Created on:  12/18/26

Map of model component names to their output tables in ``core_schema.sql``.

"""

# pyomo Var ``local_name`` (the keys of the electricity postprocessor's ``core_variable_indices``)
# -> output table name in ``core_schema.sql``
TABLE_NAME: dict[str, str] = {
    'generation_total': 'generation_total',
    'capacity_builds': 'capacity_builds',
    'capacity_retirements': 'capacity_retirements',
    'capacity_total': 'capacity_total',
    'storage_inflow': 'storage_inflow',
    'storage_outflow': 'storage_outflow',
    'storage_level': 'storage_level',
    'trade_interregional': 'trade_interregional',
    'trade_international': 'trade_international',
    'unmet_load': 'unmet_load',
}

# natural gas model component name (the keys of the NG sequencer's ``LEDGER_VARIABLES``, plus
# ``gas_price`` for the demand-balance dual) -> output table name in ``core_schema.sql``
NG_TABLE_NAME: dict[str, str] = {
    name: f'ng_{name}'
    for name in (
        'sstep',
        'production_total',
        'pipe_flow',
        'lng_import',
        'lng_export_step',
        'stor_inject',
        'stor_withdraw',
        'unserved',
        'slack_demand',
        'gas_price',
    )
}
