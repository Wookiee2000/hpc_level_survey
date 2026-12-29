def classFactory(iface):
    from .hpc_survey_plugin import HPCSurveyPlugin
    return HPCSurveyPlugin(iface)
