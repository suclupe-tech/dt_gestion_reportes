from odoo import http
from odoo.http import request


class StoreTransferTicketController(http.Controller):

    # ============================================================
    # TICKET 80 MM PARA TRF/XXXXX
    #
    # Busca directamente la transferencia de negocio
    # dt.store.transfer.
    #
    # NO utiliza los stock.picking técnicos de tránsito ni las
    # correcciones internas, por lo que el ticket mostrará siempre
    # la cantidad final real de la transferencia.
    # ============================================================
    @http.route(
        "/dt_gestion_reportes/store_transfer/ticket/<int:transfer_id>",
        type="http",
        auth="user",
        website=False,
    )
    def imprimir_store_transfer_ticket(self, transfer_id, **kwargs):

        transfer = request.env["dt.store.transfer"].browse(transfer_id).exists()

        if not transfer:
            return request.not_found()

        return request.render(
            "dt_gestion_reportes.store_transfer_ticket_html",
            {
                "docs": transfer,
                "company": transfer.company_id,
            },
        )
