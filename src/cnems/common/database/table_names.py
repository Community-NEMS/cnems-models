"""
Created as part of the C-NEMS Project.

Written by:  J. F. Hyink
Written with:  Claude Opus 5.5 (Anthropic)
Contact:  jeff@westernspark.us
Created on:  12/18/26

Map of model variable names to their output tables in ``core_schema.sql``.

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
