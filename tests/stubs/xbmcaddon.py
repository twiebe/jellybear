class Addon:
    SETTINGS: dict = {}

    def __init__(self, id="plugin.video.jellybear"):
        self.id = id

    def getSetting(self, key):
        return str(self.SETTINGS.get(key, ""))

    def setSetting(self, key, value):
        self.SETTINGS[key] = value

    def getLocalizedString(self, string_id):
        return str(string_id)

    def getAddonInfo(self, key):
        return {"id": self.id, "version": "0.1.0", "profile": "special://profile/addon_data/" + self.id + "/"}.get(key, "")
