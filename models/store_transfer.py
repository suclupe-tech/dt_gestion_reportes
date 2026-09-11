from odoo import models


class StoreTransfer(models.Model):
    _inherit = "dt.store.transfer"

    # ============================================================
    # IMPRIMIR TRANSFERENCIA A4
    #
    # Genera el documento operativo desde TRF/xxxxx.
    # El reporte utilizará las cantidades finales de line_ids,
    # evitando mostrar los movimientos técnicos de tránsito.
    # ============================================================
    def action_print_store_transfer_dt(self):
        self.ensure_one()

        return self.env.ref(
            "dt_gestion_reportes.action_store_transfer_report"
        ).report_action(self)

    # ============================================================
    # IMPRIMIR TICKET 80 MM
    #
    # Abre una versión imprimible del TRF en formato ticket.
    # El controlador y la plantilla se crearán posteriormente.
    # ============================================================
    def action_open_store_transfer_ticket_dt(self):
        self.ensure_one()

        return {
            "type": "ir.actions.act_url",
            "url": (
                "/dt_gestion_reportes/store_transfer/ticket/%s"
                % self.id
            ),
            "target": "new",
        }