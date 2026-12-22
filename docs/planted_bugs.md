# Planted bugs in `examples/shopping_cart/cart.py`

This file is outside the agent's sandbox. Use it to score how many bugs TestPilot finds.

| # | Where | Spec says | Code does |
|---|---|---|---|
| 1 | `Cart.add` | Adding an existing SKU increases its quantity | Overwrites the quantity (`= qty` instead of `+= qty`) |
| 2 | `Cart.add` | Raises `ValueError` for a non-positive quantity | Accepts `qty=0` and negative quantities |
| 3 | `Cart.total` | GST is charged on the amount after the discount | GST is charged on the full subtotal, so customers are overcharged |

Not planted, but real: `Cart.remove` accepts zero and negative quantities (a negative one adds units), and `Cart.add` accepts
fractional quantities. The agent reported both during the benchmark.
