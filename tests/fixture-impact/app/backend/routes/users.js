const express = require('express');
const service = require('../services/userService');

const router = express.Router();

router.get('/api/users', (req, res) => res.json(service.list()));
router.get('/api/users/:id', (req, res) => res.json(service.get(req.params.id) || null));
router.put('/api/users/:id?', (req, res) => res.json(service.save({ ...req.body, id: req.params.id })));

module.exports = router;
