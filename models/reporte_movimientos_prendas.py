from collections import defaultdict
from datetime import datetime, time, timedelta

import pytz

from odoo import models, fields


class PosConfig(models.Model):
    _inherit = "pos.config"

    def get_reporte_movimientos_prendas(self, fecha=None):
        self.ensure_one()

        # Primero comprobar que el usuario tenga acceso al POS solicitado
        self.check_access("read")

        # El cálculo interno del reporte necesita leer movimientos
        # relacionados aunque existan restricciones por tienda.
        self = self.sudo()

        # =========================
        # FECHA DEL REPORTE
        # =========================
        if fecha:
            fecha_reporte = fields.Date.to_date(fecha)
        else:
            fecha_reporte = fields.Date.context_today(self)

        # Trabajamos con el día completo según zona horaria del usuario
        tz_name = self.env.user.tz or "America/Lima"
        tz = pytz.timezone(tz_name)

        inicio_local = tz.localize(datetime.combine(fecha_reporte, time.min))
        fin_local = inicio_local + timedelta(days=1)

        inicio_utc = inicio_local.astimezone(pytz.UTC).replace(tzinfo=None)
        fin_utc = fin_local.astimezone(pytz.UTC).replace(tzinfo=None)

        # =========================
        # NOMBRE PARA IMPRESIÓN
        #
        # Si es la variante técnica SIN CLASIFICAR,
        # mostramos únicamente el nombre del modelo.
        # Las variantes reales conservan su nombre normal.
        # =========================
        def obtener_descripcion_producto(producto):
            if not producto:
                return ""

            if (
                "is_unclassified_variant" in producto._fields
                and producto.is_unclassified_variant
            ):
                return producto.product_tmpl_id.display_name

            return producto.display_name

        # =========================
        # FUNCIÓN PARA AGRUPAR
        # PRODUCTO + CANTIDAD
        # =========================
        def agregar_producto(acumulador, producto, cantidad):
            if not producto or not cantidad or cantidad <= 0:
                return

            producto_id = producto.id

            if producto_id not in acumulador:
                acumulador[producto_id] = {
                    "product_id": producto_id,
                    "descripcion": obtener_descripcion_producto(producto),
                    "cantidad": 0.0,
                }

            acumulador[producto_id]["cantidad"] += cantidad

        def restar_producto(acumulador, producto, cantidad):
            if not producto or not cantidad or cantidad <= 0:
                return

            producto_id = producto.id

            if producto_id not in acumulador:
                return

            acumulador[producto_id]["cantidad"] -= cantidad

            # Si la devolución dejó el movimiento en cero,
            # ya no debe aparecer en el reporte.
            if acumulador[producto_id]["cantidad"] <= 0:
                acumulador.pop(producto_id, None)

        # ==========================================================
        # AJUSTAR PRODUCTO CON CANTIDAD POSITIVA O NEGATIVA
        #
        # Se usa para los movimientos técnicos de TRF y DEV.
        #
        # Ejemplos:
        # Envío inicial:       +10
        # Corrección devuelta:  -2
        # Cantidad real:         8
        #
        # A diferencia de agregar_producto(), esta función acepta
        # cantidades negativas para compensar movimientos anteriores.
        # ==========================================================
        def ajustar_producto(acumulador, producto, cantidad):
            if not producto or not cantidad:
                return

            producto_id = producto.id

            if producto_id not in acumulador:
                acumulador[producto_id] = {
                    "product_id": producto_id,
                    "descripcion": obtener_descripcion_producto(producto),
                    "cantidad": 0.0,
                }

            acumulador[producto_id]["cantidad"] += cantidad

        def obtener_codigo_almacen(location):
            if not location:
                return ""

            warehouses = self.env["stock.warehouse"].sudo().search([])

            for warehouse_item in warehouses:
                view_location = warehouse_item.view_location_id

                if (
                    view_location
                    and location.parent_path
                    and view_location.parent_path
                    and location.parent_path.startswith(view_location.parent_path)
                ):
                    return warehouse_item.code or warehouse_item.name

            return ""

        # ==========================================================
        # 1. PRENDAS VENDIDAS
        # ==========================================================
        ventas_agrupadas = {}

        orders = self.env["pos.order"].search(
            [
                ("config_id", "=", self.id),
                ("date_order", ">=", inicio_utc),
                ("date_order", "<", fin_utc),
                ("state", "in", ["paid", "done"]),
            ],
            order="date_order asc, id asc",
        )

        # Solo ventas válidas
        orders = orders.filtered(
            lambda order: not getattr(order, "venta_anulada", False)
            and not getattr(order, "es_reversa_anulacion", False)
            and getattr(order, "sunat_document_type", False) in ("01", "03", "NV")
        )

        for order in orders:
            for line in order.lines:
                cantidad = line.qty or 0.0

                if cantidad <= 0:
                    continue

                agregar_producto(
                    ventas_agrupadas,
                    line.product_id,
                    cantidad,
                )

        # ==========================================================
        # APLICAR CAMBIOS DE PRENDA REALIZADOS EL MISMO DÍA
        # ==========================================================

        cambios = self.env["pos.order.edit"].search(
            [
                ("pos_order_id", "in", orders.ids),
                ("pos_config_id", "=", self.id),
                ("tipo_operacion", "=", "cambio"),
                ("estado", "=", "aprobado"),
                ("fecha", ">=", inicio_utc),
                ("fecha", "<", fin_utc),
            ],
            order="fecha asc, id asc",
        )

        for cambio in cambios:

            # ------------------------------------------
            # RESTAR PRENDAS DEVUELTAS
            # ------------------------------------------
            for devolucion in cambio.return_line_ids.filtered(
                lambda l: l.qty_return > 0
            ):

                producto = devolucion.product_id
                cantidad = devolucion.qty_return or 0.0

                if not producto or cantidad <= 0:
                    continue

                producto_id = producto.id

                if producto_id not in ventas_agrupadas:
                    ventas_agrupadas[producto_id] = {
                        "product_id": producto_id,
                        "descripcion": obtener_descripcion_producto(producto),
                        "cantidad": 0.0,
                    }

                ventas_agrupadas[producto_id]["cantidad"] -= cantidad

            # ------------------------------------------
            # SUMAR PRENDAS NUEVAS ENTREGADAS
            # ------------------------------------------
            for nueva in cambio.line_ids.filtered(lambda l: l.qty > 0):

                agregar_producto(
                    ventas_agrupadas,
                    nueva.product_id,
                    nueva.qty,
                )

        # Eliminar productos que terminaron en cero
        ventas = [item for item in ventas_agrupadas.values() if item["cantidad"] > 0]

        ventas.sort(key=lambda item: (item["descripcion"] or "").lower())

        total_vendidas = sum(item["cantidad"] for item in ventas)

        # ==========================================================
        # ALMACÉN RELACIONADO AL POS
        # ==========================================================
        picking_type = self.picking_type_id
        warehouse = picking_type.warehouse_id if picking_type else False

        # ==========================================================
        # ESTRUCTURAS PARA TRANSFERENCIAS Y DEVOLUCIONES
        #
        # Las TRF y las DEV se guardan por separado para que el
        # reporte no confunda una transferencia normal con una
        # devolución de mercadería.
        # ==========================================================

        # Transferencias normales TRF
        transferencias_salida = defaultdict(dict)
        ingresos_agrupados = defaultdict(dict)

        # Devoluciones formales DEV
        devoluciones_salida = defaultdict(dict)
        devoluciones_ingreso = defaultdict(dict)

        # ==========================================================
        # 2. TRANSFERENCIAS DE PRENDAS
        #
        # Este bloque soporta dos tipos de movimientos:
        #
        # 1. Movimientos antiguos de Odoo:
        #       Almacén A -> Almacén B
        #
        # 2. Nuevo flujo TRF / DEV:
        #       Almacén origen -> Tránsito -> Almacén destino
        #
        # Los movimientos técnicos no se muestran como "Tránsito".
        # Para el reporte se utiliza el origen y destino comercial
        # registrados en la transferencia TRF.
        # ==========================================================
        if warehouse and warehouse.view_location_id:

            view_location = warehouse.view_location_id

            # ------------------------------------------------------
            # Buscar movimientos internos terminados durante el día.
            #
            # Ya no exigimos que ambas ubicaciones tengan uso
            # "internal", porque las nuevas TRF utilizan una
            # ubicación técnica de tránsito.
            # ------------------------------------------------------
            pickings = self.env["stock.picking"].search(
                [
                    ("state", "=", "done"),
                    ("date_done", ">=", inicio_utc),
                    ("date_done", "<", fin_utc),
                    ("picking_type_id.code", "=", "internal"),
                ],
                order="date_done asc, id asc",
            )

            for picking in pickings:

                helper_move = picking.move_ids[:1]

                if not helper_move:
                    continue

                # --------------------------------------------------
                # Determinar si el origen físico pertenece realmente
                # al almacén del POS.
                #
                # Se separa parent_path por IDs para evitar falsos
                # positivos. Por ejemplo, el almacén ID 4 NO debe
                # coincidir con una ubicación cuyo parent_path sea
                # "13/14/".
                # --------------------------------------------------
                origen_path_ids = (
                    (picking.location_id.parent_path or "").strip("/").split("/")
                )

                origen_es_tienda = (
                    picking.location_id == view_location
                    or str(view_location.id) in origen_path_ids
                )

                # --------------------------------------------------
                # Determinar si el destino físico pertenece realmente
                # al almacén del POS usando el mismo criterio seguro.
                # --------------------------------------------------
                destino_path_ids = (
                    (picking.location_dest_id.parent_path or "").strip("/").split("/")
                )

                destino_es_tienda = (
                    picking.location_dest_id == view_location
                    or str(view_location.id) in destino_path_ids
                )

                # Movimientos realizados completamente dentro del
                # mismo almacén no forman parte de este reporte.
                if origen_es_tienda and destino_es_tienda:
                    continue

                # ==================================================
                # NUEVO FLUJO TRF / DEV
                # ==================================================
                if getattr(picking, "is_store_transfer_technical", False):

                    transfer = getattr(picking, "store_transfer_id", False)

                    # Todo movimiento técnico válido debe estar
                    # relacionado con una transferencia TRF.
                    if not transfer:
                        continue

                    origin_text = (picking.origin or "").strip().upper()

                    # ------------------------------------------------
                    # Una DEV utiliza la transferencia original como
                    # referencia, pero invierte origen y destino.
                    #
                    # TRF:
                    #   Gamarra -> Huánuco
                    #
                    # DEV:
                    #   Huánuco -> Gamarra
                    # ------------------------------------------------
                    es_devolucion_dev = origin_text.startswith("DEV/")

                    if es_devolucion_dev:
                        almacen_origen_negocio = transfer.destination_warehouse_id
                        almacen_destino_negocio = transfer.source_warehouse_id
                    else:
                        almacen_origen_negocio = transfer.source_warehouse_id
                        almacen_destino_negocio = transfer.destination_warehouse_id

                    if not almacen_origen_negocio or not almacen_destino_negocio:
                        continue

                    # ==================================================
                    # ESTA TIENDA ES EL ORIGEN DEL TRF / DEV
                    # ==================================================
                    if warehouse == almacen_origen_negocio:

                        destino = (
                            almacen_destino_negocio.code
                            or almacen_destino_negocio.name
                            or "Almacén destino"
                        )

                        # Tienda -> Tránsito
                        # Es una salida real.
                        if origen_es_tienda and not destino_es_tienda:
                            signo = 1

                        # Tránsito -> Tienda
                        # Es una corrección o anulación de una salida.
                        elif destino_es_tienda and not origen_es_tienda:
                            signo = -1

                        else:
                            continue

                        # Las devoluciones DEV se muestran separadas de las TRF normales.
                        if es_devolucion_dev:
                            destino_acumulador = devoluciones_salida[destino]
                        else:
                            destino_acumulador = transferencias_salida[destino]

                        for move in picking.move_ids:

                            cantidad = (
                                move.quantity
                                if "quantity" in move._fields
                                else move.product_uom_qty
                            )

                            ajustar_producto(
                                destino_acumulador,
                                move.product_id,
                                cantidad * signo,
                            )

                    # ==================================================
                    # ESTA TIENDA ES EL DESTINO DEL TRF / DEV
                    # ==================================================
                    elif warehouse == almacen_destino_negocio:

                        origen = (
                            almacen_origen_negocio.code
                            or almacen_origen_negocio.name
                            or "Almacén origen"
                        )

                        # Tránsito -> Tienda
                        # Es un ingreso real.
                        if destino_es_tienda and not origen_es_tienda:
                            signo = 1

                        # Tienda -> Tránsito
                        # Es una reversión técnica de un ingreso.
                        elif origen_es_tienda and not destino_es_tienda:
                            signo = -1

                        else:
                            continue

                        # Las recepciones de DEV también se muestran en su propia sección.
                        if es_devolucion_dev:
                            origen_acumulador = devoluciones_ingreso[origen]
                        else:
                            origen_acumulador = ingresos_agrupados[origen]

                        for move in picking.move_ids:

                            cantidad = (
                                move.quantity
                                if "quantity" in move._fields
                                else move.product_uom_qty
                            )

                            ajustar_producto(
                                origen_acumulador,
                                move.product_id,
                                cantidad * signo,
                            )

                    # El movimiento técnico ya fue interpretado.
                    # No debe entrar otra vez en la lógica antigua.
                    continue

                # ==================================================
                # FLUJO ANTIGUO DE ODOO
                #
                # A partir de aquí conservamos exclusivamente los
                # movimientos directos internal -> internal.
                # ==================================================
                if (
                    picking.location_id.usage != "internal"
                    or picking.location_dest_id.usage != "internal"
                ):
                    continue

                # ==================================================
                # DEVOLUCIONES DE ODOO DEL MISMO DÍA
                # ==================================================
                movimientos_devolucion = picking.move_ids.filtered(
                    lambda m: (
                        m.origin_returned_move_id
                        and m.origin_returned_move_id.picking_id
                        and m.origin_returned_move_id.picking_id.date_done
                        and inicio_utc
                        <= m.origin_returned_move_id.picking_id.date_done
                        < fin_utc
                    )
                )

                if movimientos_devolucion:

                    for move in movimientos_devolucion:

                        movimiento_original = move.origin_returned_move_id

                        cantidad = (
                            move.quantity
                            if "quantity" in move._fields
                            else move.product_uom_qty
                        )

                        # ------------------------------------------
                        # La devolución SALE de esta tienda.
                        # Significa que originalmente había INGRESADO.
                        # ------------------------------------------
                        if origen_es_tienda and not destino_es_tienda:

                            origen_original = obtener_codigo_almacen(
                                movimiento_original.location_id
                            )

                            if not origen_original:
                                origen_original = movimiento_original.dt_location_label(
                                    movimiento_original.location_id
                                )

                            restar_producto(
                                ingresos_agrupados[origen_original],
                                move.product_id,
                                cantidad,
                            )

                        # ------------------------------------------
                        # La devolución INGRESA a esta tienda.
                        # Significa que originalmente había SALIDO.
                        # ------------------------------------------
                        elif destino_es_tienda and not origen_es_tienda:

                            destino_original = movimiento_original.dt_location_label(
                                movimiento_original.location_dest_id
                            )

                            if destino_original:
                                restar_producto(
                                    transferencias_salida[destino_original],
                                    move.product_id,
                                    cantidad,
                                )

                    # Ya procesamos esta devolución.
                    continue

                # ==================================================
                # SALIDAS ANTIGUAS A OTRO ALMACÉN
                # ==================================================
                if origen_es_tienda and not destino_es_tienda:

                    destino = helper_move.dt_location_label(picking.location_dest_id)

                    if not destino:
                        continue

                    destino_acumulador = transferencias_salida[destino]

                    for move in picking.move_ids:

                        cantidad = (
                            move.quantity
                            if "quantity" in move._fields
                            else move.product_uom_qty
                        )

                        agregar_producto(
                            destino_acumulador,
                            move.product_id,
                            cantidad,
                        )

                # ==================================================
                # INGRESOS ANTIGUOS DESDE OTRO ALMACÉN
                # ==================================================
                elif destino_es_tienda and not origen_es_tienda:

                    origen = obtener_codigo_almacen(picking.location_id)

                    if not origen:
                        origen = helper_move.dt_location_label(picking.location_id)

                    origen_acumulador = ingresos_agrupados[origen]

                    for move in picking.move_ids:

                        cantidad = (
                            move.quantity
                            if "quantity" in move._fields
                            else move.product_uom_qty
                        )

                        agregar_producto(
                            origen_acumulador,
                            move.product_id,
                            cantidad,
                        )

        # =========================
        # PREPARAR SALIDAS
        # =========================
        transferencias = []
        total_transferidas = 0.0

        for destino, productos in sorted(
            transferencias_salida.items(),
            key=lambda item: item[0].lower(),
        ):
            # Solo mostrar cantidades finales positivas.
            # Las correcciones/anulaciones pueden generar ajustes negativos.
            lineas = [item for item in productos.values() if item["cantidad"] > 0]

            if not lineas:
                continue

            lineas.sort(key=lambda item: (item["descripcion"] or "").lower())

            total_destino = sum(item["cantidad"] for item in lineas)

            total_transferidas += total_destino

            transferencias.append(
                {
                    "destino": destino,
                    "lineas": lineas,
                    "total": total_destino,
                }
            )

        # =========================
        # PREPARAR INGRESOS
        # =========================
        ingresos = []

        for origen, productos in sorted(
            ingresos_agrupados.items(),
            key=lambda item: item[0].lower(),
        ):
            for producto in productos.values():

                # No mostrar ajustes negativos o completamente anulados.
                if producto["cantidad"] <= 0:
                    continue

                ingresos.append(
                    {
                        "origen": origen,
                        "product_id": producto["product_id"],
                        "descripcion": producto["descripcion"],
                        "cantidad": producto["cantidad"],
                    }
                )

        ingresos.sort(
            key=lambda item: (
                (item["origen"] or "").lower(),
                (item["descripcion"] or "").lower(),
            )
        )

        total_ingresadas = sum(item["cantidad"] for item in ingresos)

        # ==========================================================
        # PREPARAR DEVOLUCIONES ENVIADAS
        #
        # Se genera una sola lista de movimientos.
        # Cada fila conserva el almacén DESTINO para que el ticket
        # pueda mostrar varias devoluciones sin crear una tabla
        # independiente por cada almacén.
        # ==========================================================
        devoluciones_enviadas = []

        for destino, productos in sorted(
            devoluciones_salida.items(),
            key=lambda item: item[0].lower(),
        ):
            for producto in productos.values():

                # No mostrar devoluciones completamente anuladas
                # ni ajustes cuyo resultado final sea cero.
                if producto["cantidad"] <= 0:
                    continue

                devoluciones_enviadas.append(
                    {
                        "destino": destino,
                        "product_id": producto["product_id"],
                        "descripcion": producto["descripcion"],
                        "cantidad": producto["cantidad"],
                    }
                )

        # Ordenar primero por destino y luego por producto.
        devoluciones_enviadas.sort(
            key=lambda item: (
                (item["destino"] or "").lower(),
                (item["descripcion"] or "").lower(),
            )
        )

        # Total general de prendas devueltas desde esta tienda.
        total_devoluciones_enviadas = sum(
            item["cantidad"] for item in devoluciones_enviadas
        )

        # ==========================================================
        # PREPARAR DEVOLUCIONES RECIBIDAS
        #
        # Son documentos DEV que llegaron físicamente desde otra
        # tienda hacia esta tienda.
        # ==========================================================
        devoluciones_recibidas = []

        for origen, productos in sorted(
            devoluciones_ingreso.items(),
            key=lambda item: item[0].lower(),
        ):
            for producto in productos.values():

                if producto["cantidad"] <= 0:
                    continue

                devoluciones_recibidas.append(
                    {
                        "origen": origen,
                        "product_id": producto["product_id"],
                        "descripcion": producto["descripcion"],
                        "cantidad": producto["cantidad"],
                    }
                )

        devoluciones_recibidas.sort(
            key=lambda item: (
                (item["origen"] or "").lower(),
                (item["descripcion"] or "").lower(),
            )
        )

        total_devoluciones_recibidas = sum(
            item["cantidad"] for item in devoluciones_recibidas
        )

        # ==========================================================
        # RESULTADO ÚNICO
        # POS Y BACKEND UTILIZARÁN LOS MISMOS DATOS
        # ==========================================================
        return {
            "titulo": "REPORTE DE MOVIMIENTOS DE PRENDAS",
            "tienda": self.name or "",
            "fecha": fecha_reporte.strftime("%d/%m/%Y"),
            # Ventas
            "ventas": ventas,
            "totalVendidas": total_vendidas,
            # Transferencias normales TRF
            "transferencias": transferencias,
            "totalTransferidas": total_transferidas,
            "ingresos": ingresos,
            "totalIngresadas": total_ingresadas,
            # Devoluciones formales DEV
            "devolucionesEnviadas": devoluciones_enviadas,
            "totalDevolucionesEnviadas": total_devoluciones_enviadas,
            "devolucionesRecibidas": devoluciones_recibidas,
            "totalDevolucionesRecibidas": total_devoluciones_recibidas,
        }
