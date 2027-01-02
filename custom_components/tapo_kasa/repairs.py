"""Fix flow of the repair issue of the detection sensors left disabled.

The flow opens on a menu that lists the sensors and offers to enable them or to
ignore the issue: the interface of Home Assistant offers no other way to ignore
an issue that has a fix flow.
"""

from homeassistant.components.repairs import RepairsFlow, RepairsFlowResult
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er, issue_registry as ir

from .const import DOMAIN
from .disabled_sensors import sensor_ids
from .issues import TapoKasaIssueData


class TapoKasaDisabledSensorsFlow(RepairsFlow):
    """Offer to enable the sensors of the issue, or to ignore the issue."""

    async def async_step_init(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Show the sensors, with the choice to enable them or to ignore the issue.

        The interface adds the placeholders of the issue to those of the step.
        """
        return self.async_show_menu(step_id="init", menu_options=["confirm", "ignore"])

    async def async_step_confirm(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Enable the sensors shown that the issue still lists.

        The issue follows the sensors and their switches while the dialog is
        open, as long as the entry is loaded; otherwise the registry alone tells
        which sensors are still to be enabled, and the issue left without any is
        deleted here. Home Assistant reloads the entry by itself some time after
        an entity is enabled.
        """
        registry = er.async_get(self.hass)
        issue = ir.async_get(self.hass).async_get_issue(DOMAIN, self.issue_id)
        disabled = {
            sensor.id: sensor.entity_id
            for sensor_id in sensor_ids(None if issue is None else issue.data)
            if (sensor := registry.async_get(sensor_id)) is not None
            and sensor.disabled_by is er.RegistryEntryDisabler.INTEGRATION
        }
        if chosen := [
            disabled[sensor_id]
            for sensor_id in sensor_ids(self.data)
            if sensor_id in disabled
        ]:
            for entity_id in chosen:
                registry.async_update_entity(entity_id, disabled_by=None)
            return self.async_create_entry(data={})
        if not disabled:
            ir.async_delete_issue(self.hass, DOMAIN, self.issue_id)
        return self.async_abort(reason="nothing_to_enable")

    async def async_step_ignore(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Ignore the issue, which Home Assistant keeps as the flow is aborted."""
        if ir.async_get(self.hass).async_get_issue(DOMAIN, self.issue_id) is None:
            return self.async_abort(reason="nothing_to_enable")
        ir.async_ignore_issue(self.hass, DOMAIN, self.issue_id, True)
        return self.async_abort(reason="issue_ignored")


async def async_create_fix_flow(
    hass: HomeAssistant, issue_id: str, data: TapoKasaIssueData | None
) -> RepairsFlow:
    """Return the fix flow of the only issue that has one."""
    return TapoKasaDisabledSensorsFlow()
