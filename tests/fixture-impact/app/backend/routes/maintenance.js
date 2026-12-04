const express = require('express');
const service = require('../services/workOrderService');

const router = express.Router();

router.get('/api/maintenance', (req, res) => res.json(service.list()));
router.get('/api/maintenance/:id', (req, res) => res.json(service.get(req.params.id) || null));
router.put('/api/maintenance/:id?', (req, res) => res.json(service.save({ ...req.body, id: req.params.id })));

module.exports = router;
